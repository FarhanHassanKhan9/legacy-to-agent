from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from nv_dispatch.main import Chaos, create_app

KEY = {"X-DSP-KEY": "test-key"}


@pytest.fixture
def client():
    app = create_app(db_path=":memory:", chaos=Chaos(seed=1), api_key="test-key")
    return TestClient(app)


def next_weekday() -> str:
    d = date.today() + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.strftime("%Y%m%d")


def test_auth_is_reported_in_body_not_status(client):
    r = client.get("/DSP/GetCustByPhone", params={"PHN": "5125550001"})
    assert r.status_code == 200
    assert "ERR-01 AUTH FAILED" in r.text


def test_customer_lookup_strips_formatting(client):
    r = client.get("/DSP/GetCustByPhone", params={"PHN": "(512) 555-0001"}, headers=KEY)
    assert "<STATUS>OK</STATUS>" in r.text
    assert "<CUST_ID>C100001</CUST_ID>" in r.text


def test_out_of_area_zip(client):
    r = client.get("/DSP/GetBranchByZip", params={"ZIP": "10001"}, headers=KEY)
    assert "ERR-40 OUT OF AREA" in r.text


def test_booking_is_not_idempotent(client):
    """Posting the same booking twice on different slots creates two jobs: the gateway must prevent this."""
    dt = next_weekday()
    base = {"CUST_ID": "C100001", "BR_CD": "AUS1", "DT": dt, "SKILL": "HVAC", "EXT_REF": "same-ref"}
    slots = client.get("/DSP/GetSlots", params={"BR_CD": "AUS1", "DT": dt, "SKILL": "HVAC"}, headers=KEY)
    assert "<SLOT>" in slots.text
    r1 = client.post("/DSP/BookJob", data={**base, "TECH_ID": "T1001", "WIN": "W1"}, headers=KEY)
    r2 = client.post("/DSP/BookJob", data={**base, "TECH_ID": "T1001", "WIN": "W2"}, headers=KEY)
    assert "<JOB_NO>" in r1.text and "<JOB_NO>" in r2.text
    by_ref = client.get("/DSP/GetJobByRef", params={"EXT_REF": "same-ref"}, headers=KEY)
    assert by_ref.text.count("<JOBREC>") == 2


def test_double_booking_same_slot_rejected(client):
    dt = next_weekday()
    form = {"CUST_ID": "C100001", "BR_CD": "AUS1", "TECH_ID": "T1001", "DT": dt, "WIN": "W1", "SKILL": "HVAC"}
    assert "<JOB_NO>" in client.post("/DSP/BookJob", data=form, headers=KEY).text
    assert "ERR-31 SLOT TAKEN" in client.post("/DSP/BookJob", data=form, headers=KEY).text


def test_ghost_commit_writes_row_but_fails_response():
    app = create_app(db_path=":memory:", chaos=Chaos(seed=1, ghost_rate=1.0), api_key="test-key")
    client = TestClient(app)
    form = {"CUST_ID": "C100001", "BR_CD": "AUS1", "TECH_ID": "T1001", "DT": next_weekday(),
            "WIN": "W1", "SKILL": "HVAC", "EXT_REF": "ghost-1"}
    assert client.post("/DSP/BookJob", data=form, headers=KEY).status_code == 503
    assert "<JOBREC>" in client.get("/DSP/GetJobByRef", params={"EXT_REF": "ghost-1"}, headers=KEY).text


def test_problem_description_is_truncated_and_uppercased(client):
    form = {"CUST_ID": "C100001", "BR_CD": "AUS1", "TECH_ID": "T1001", "DT": next_weekday(), "WIN": "W3",
            "SKILL": "HVAC", "PROB_DESC": "the upstairs ac unit is blowing warm air and making a grinding noise"}
    job_no = client.post("/DSP/BookJob", data=form, headers=KEY).text.split("<JOB_NO>")[1].split("<")[0]
    job = client.get("/DSP/GetJob", params={"JOB_NO": job_no}, headers=KEY).text
    assert "THE UPSTAIRS AC UNIT IS BLOWING WARM AIR AND MAKING A GRINDI<" in job
