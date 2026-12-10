import httpx
import pytest

from gateway.domain import external_ref

from .conftest import AUTH

pytestmark = pytest.mark.asyncio

CALLER = {"phone": "(512) 555-0001", "name": "Test Caller", "address": "120 Pecan St", "city": "Austin",
          "zip": "78727"}


async def first_slot(gw, service="ac_repair", zip_="78727"):
    r = await gw.get("/v1/availability", params={"service": service, "zip": zip_, "days": 5})
    assert r.status_code == 200, r.text
    return r.json()["slots"][0]


def booking_body(slot_id, **kw):
    return {"call_id": "call-1", "slot_id": slot_id, "service": "ac_repair",
            "problem_summary": "Upstairs AC blowing warm air", "customer": CALLER, **kw}


def legacy_jobs_with_ref(gw, key):
    return gw.legacy.state.db.query("SELECT * FROM JOB WHERE EXT_REF = ?", (external_ref(key),))


async def test_requires_token(gw):
    r = await gw.get("/v1/services", headers={"Authorization": "Bearer wrong"})
    assert r.status_code == 401


async def test_customer_lookup_translates_legacy_names(gw):
    r = await gw.get("/v1/customers/lookup", params={"phone": "+1 512-555-0001"})
    body = r.json()
    assert body["found"] is True
    name = body["customers"][0]["name"]
    assert "," not in name and name == name.title()


async def test_unknown_caller(gw):
    r = await gw.get("/v1/customers/lookup", params={"phone": "512-555-9999"})
    assert r.json() == {"found": False, "customers": []}


async def test_out_of_area(gw):
    r = await gw.get("/v1/availability", params={"service": "ac_repair", "zip": "10001"})
    assert r.status_code == 422 and r.json()["error"] == "out_of_area"
    r = await gw.get("/v1/service-area/10001")
    assert r.json()["served"] is False


async def test_quote_uses_regional_price(gw):
    central = (await gw.get("/v1/quote", params={"service": "ac_repair", "zip": "78727"})).json()
    north = (await gw.get("/v1/quote", params={"service": "ac_repair", "zip": "75201"})).json()
    assert central["diagnostic_fee_usd"] == 89.0
    assert north["diagnostic_fee_usd"] > central["diagnostic_fee_usd"]
    assert "Estimate only" in central["disclosure"]


async def test_booking_happy_path_and_replay(gw):
    slot = await first_slot(gw)
    headers = {**AUTH, "Idempotency-Key": "call-1-book-1"}
    r1 = await gw.post("/v1/bookings", json=booking_body(slot["slot_id"]), headers=headers)
    assert r1.status_code == 201, r1.text
    r2 = await gw.post("/v1/bookings", json=booking_body(slot["slot_id"]), headers=headers)
    assert r2.status_code == 201
    assert r2.headers["Idempotent-Replay"] == "true"
    assert r1.json()["booking_id"] == r2.json()["booking_id"]
    assert len(legacy_jobs_with_ref(gw, "call-1-book-1")) == 1
    assert r1.json()["booking_id"] in r1.json()["confirmation_read_back"]


async def test_key_reuse_with_different_body_is_rejected(gw):
    slot = await first_slot(gw)
    headers = {**AUTH, "Idempotency-Key": "call-1-book-2"}
    assert (await gw.post("/v1/bookings", json=booking_body(slot["slot_id"]), headers=headers)).status_code == 201
    r = await gw.post("/v1/bookings", json=booking_body(slot["slot_id"], priority="urgent"), headers=headers)
    assert r.status_code == 422 and r.json()["error"] == "idempotency_key_reused"


async def test_ghost_commit_is_recovered_exactly_once(gw):
    """Legacy writes the job and then returns 503. The caller must get one booking, not zero or two."""
    slot = await first_slot(gw)
    gw.legacy.state.chaos.ghost_rate = 1.0
    r = await gw.post("/v1/bookings", json=booking_body(slot["slot_id"]),
                      headers={**AUTH, "Idempotency-Key": "ghost-key-1"})
    assert r.status_code == 201, r.text
    jobs = legacy_jobs_with_ref(gw, "ghost-key-1")
    assert len(jobs) == 1 and jobs[0]["JOB_NO"] == r.json()["booking_id"]


async def test_flaky_legacy_is_absorbed_by_retries(gw):
    gw.legacy.state.chaos.fail_rate = 0.3
    for _ in range(10):
        r = await gw.get("/v1/availability", params={"service": "drain_cleaning", "zip": "77024", "days": 2})
        assert r.status_code in (200, 503)
    ok = [await gw.get("/v1/service-area/78727") for _ in range(10)]
    assert sum(r.status_code == 200 for r in ok) >= 9


async def test_forged_slot_is_rejected(gw):
    slot = await first_slot(gw)
    forged = slot["slot_id"][:-3] + ("AAA" if not slot["slot_id"].endswith("AAA") else "BBB")
    r = await gw.post("/v1/bookings", json=booking_body(forged), headers={**AUTH, "Idempotency-Key": "forged-01"})
    assert r.status_code == 422 and r.json()["error"] == "invalid_slot"


async def test_slot_taken_returns_409_and_key_is_reusable(gw):
    slot = await first_slot(gw)
    a = await gw.post("/v1/bookings", json=booking_body(slot["slot_id"]), headers={**AUTH, "Idempotency-Key": "first-key"})
    assert a.status_code == 201
    other = {**CALLER, "phone": "512-555-0002"}
    b = await gw.post("/v1/bookings", json=booking_body(slot["slot_id"], customer=other),
                      headers={**AUTH, "Idempotency-Key": "second-key"})
    assert b.status_code == 409 and b.json()["error"] == "slot_taken"


async def test_cancel_only_by_owning_phone(gw):
    slot = await first_slot(gw)
    booked = (await gw.post("/v1/bookings", json=booking_body(slot["slot_id"]),
                            headers={**AUTH, "Idempotency-Key": "cancel-key"})).json()
    bid = booked["booking_id"]
    listed = (await gw.get("/v1/bookings", params={"phone": CALLER["phone"]})).json()["bookings"]
    assert any(b["booking_id"] == bid for b in listed)
    wrong = await gw.post(f"/v1/bookings/{bid}/cancel", params={"phone": "5125550002", "call_id": "c2"})
    assert wrong.status_code == 404
    right = await gw.post(f"/v1/bookings/{bid}/cancel", params={"phone": CALLER["phone"], "call_id": "c2"})
    assert right.json()["cancelled"] is True


async def test_emergency_escalation_returns_transfer_number(gw):
    r = await gw.post("/v1/escalations", json={"call_id": "c3", "zip": "78727", "phone": "5125550001",
                                               "reason": "Caller smells gas near the furnace"})
    assert r.status_code == 200
    assert r.json()["action"] == "transfer" and r.json()["transfer_to"].startswith("+1512555")


async def test_legacy_outage_opens_circuit_and_offers_callback(gw_factory):
    calls = {"n": 0}

    def down(request):
        calls["n"] += 1
        raise httpx.ConnectError("connection refused")

    gw = await gw_factory(httpx.MockTransport(down), breaker_failure_threshold=3, legacy_max_attempts=3)
    r = await gw.get("/v1/availability", params={"service": "ac_repair", "zip": "78727"})
    assert r.status_code == 503 and r.json()["fallback"] == "offer_callback"
    before = calls["n"]
    r = await gw.get("/v1/service-area/78727")
    assert r.status_code == 503
    assert calls["n"] == before, "open circuit must not hit the legacy system"

    cb = await gw.post("/v1/callbacks", json={"call_id": "c4", "phone": "512 555 0101", "reason": "AC out"})
    assert cb.status_code == 201
    queue = (await gw.get("/v1/callbacks")).json()["callbacks"]
    assert queue[0]["phone"] == "5125550101"
    ready = (await gw.get("/readyz")).json()
    assert ready["legacy_circuit"] == "open"


async def test_audit_trail_has_no_raw_pii(gw):
    slot = await first_slot(gw)
    await gw.post("/v1/bookings", json=booking_body(slot["slot_id"], call_id="audit-call"),
                  headers={**AUTH, "Idempotency-Key": "audit-key"})
    await gw.post("/v1/escalations", json={"call_id": "audit-call", "zip": "78727", "phone": "5125550001",
                                           "reason": "Call me back at 512-555-0001, I'm at 120 Pecan St"})
    events = (await gw.get("/v1/calls/audit-call/audit")).json()["events"]
    blob = str(events)
    assert len(events) == 2
    assert "555-0001" not in blob and "Pecan" not in blob


async def test_ops_summary_counts_calls_bookings_and_callbacks(gw):
    slot = await first_slot(gw)
    await gw.post("/v1/bookings", json=booking_body(slot["slot_id"], call_id="ops-1"),
                  headers={**AUTH, "Idempotency-Key": "ops-key-1"})
    await gw.post("/v1/calls/ops-1/end", json={"outcome": "hangup", "duration_s": 95, "tools": ["book_appointment"]})
    await gw.post("/v1/calls/ops-2/end", json={"outcome": "agent_failed", "duration_s": 0})
    cb = (await gw.post("/v1/callbacks", json={"call_id": "ops-3", "phone": "5125550101", "reason": "AC out"})).json()
    await gw.post("/v1/calls/ops-3/end", json={"outcome": "hangup", "duration_s": 40})

    ops_headers = {"Authorization": "Bearer ops-dev-token"}
    s = (await gw.get("/v1/ops/summary", headers=ops_headers)).json()
    assert s["calls"]["total"] == 3
    assert s["calls"]["by_outcome"]["agent_failed"] == 1
    assert s["calls"]["by_outcome"]["callback_queued"] == 1  # AI hung up, but a person still has to call back
    assert s["calls"]["ai_resolved_rate"] == round(1 / 3, 3)
    assert s["bookings"]["created"] == 1 and s["bookings"]["estimated_revenue_usd"] == 350
    assert [c["phone"] for c in s["callbacks_open"]] == ["5125550101"]
    assert s["legacy"]["circuit"] == "closed"
    assert len(s["hourly"]) == 24 and sum(h["bookings"] for h in s["hourly"]) == 1
    assert next(r for r in s["recent_calls"] if r["call_id"] == "ops-1")["outcome"] == "hangup"

    done = await gw.post(f"/v1/callbacks/{cb['callback_id']}/done", headers=ops_headers)
    assert done.json()["status"] == "done"
    assert (await gw.get("/v1/ops/summary", headers=ops_headers)).json()["callbacks_open"] == []


async def test_ops_token_cannot_book_and_bad_outcome_is_rejected(gw):
    ops_headers = {"Authorization": "Bearer ops-dev-token"}
    assert (await gw.get("/v1/services", headers=ops_headers)).status_code == 401
    assert (await gw.get("/v1/ops/summary", headers={"Authorization": "Bearer nope"})).status_code == 401
    assert (await gw.post("/v1/calls/x/end", json={"outcome": "exploded"})).status_code == 422


async def test_dashboard_page_is_served(gw):
    r = await gw.get("/ops")
    assert r.status_code == 200 and "AI phone line operations" in r.text
