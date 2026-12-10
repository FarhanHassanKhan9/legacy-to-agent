import os
import time
from datetime import date

import pytest

from gateway.domain import Slot, SlotTokenError, from_legacy_name, normalize_phone, to_legacy_name
from gateway.pricebook import PriceBook
from gateway.redact import redact, redact_text
from gateway.resilience import CircuitBreaker


def test_phone_normalization():
    assert normalize_phone("+1 (512) 555-0001") == "5125550001"
    with pytest.raises(ValueError):
        normalize_phone("555-0001")


def test_name_round_trip():
    assert to_legacy_name("Maria Elena Garcia") == "GARCIA, MARIA ELENA"
    assert from_legacy_name("GARCIA, MARIA ELENA") == "Maria Elena Garcia"


def test_slot_token_round_trip_and_tamper():
    slot = Slot("AUS1", "T1001", date(2030, 1, 2), "W1", "HVAC")
    token = slot.encode("k")
    assert Slot.decode(token, "k") == slot
    with pytest.raises(SlotTokenError):
        Slot.decode(token, "other-key")


def test_redaction():
    text = "Reach me at 512-555-0142 or ana@example.com, 4410 Oak Hollow Dr"
    out = redact_text(text)
    assert "555-0142" not in out and "example.com" not in out and "Oak Hollow" not in out
    assert "[phone ..42]" in out
    assert redact({"name": "Ana Lopez", "zip": "78727"}) == {"name": "[redacted]", "zip": "78727"}


def test_circuit_breaker_half_open_cycle():
    now = [0.0]
    cb = CircuitBreaker(failure_threshold=2, reset_after_s=10, clock=lambda: now[0])
    cb.record_failure()
    cb.record_failure()
    assert cb.state == "open"
    now[0] = 11
    assert cb.state == "half_open"
    cb.record_failure()
    assert cb.state == "open"
    now[0] = 22
    cb.record_success()
    assert cb.state == "closed"


def test_pricebook_hot_reload_and_last_good_copy(tmp_path):
    path = tmp_path / "pb.csv"
    header = "SKU,DESC,REGION,DIAG_FEE,LOW_EST,HIGH_EST,EFF_DT\r\n"
    path.write_text(header + 'HV-REP,"AC",CENTRAL, $89.00 ,$150.00,$1200.00,20200101\r\n')
    pb = PriceBook(str(path))
    assert pb.get("HV-REP", "CENTRAL").diagnostic_fee_cents == 8900

    time.sleep(0.01)
    path.write_text(header + 'HV-REP,"AC",CENTRAL, $95.00 ,$150.00,$1200.00,20200101\r\n'
                    'HV-REP,"AC",CENTRAL, $500.00 ,$1,$2,29991231\r\n')  # future-dated row ignored
    os.utime(path, (time.time() + 5, time.time() + 5))
    assert pb.get("HV-REP", "CENTRAL").diagnostic_fee_cents == 9500

    path.write_text("garbage,no,header\r\n1,2,3\r\n")
    os.utime(path, (time.time() + 10, time.time() + 10))
    assert pb.get("HV-REP", "CENTRAL").diagnostic_fee_cents == 9500  # kept last good copy


def test_log_filter_redacts_urls_in_args():
    import logging
    from gateway.redact import RedactingFilter
    rec = logging.LogRecord("httpx", logging.INFO, "", 0, "HTTP Request: %s %s", ("GET", "http://x/DSP/GetCustByPhone?PHN=5125551000"), None)
    RedactingFilter().filter(rec)
    assert "5125551000" not in rec.getMessage() and "[phone ..00]" in rec.getMessage()
