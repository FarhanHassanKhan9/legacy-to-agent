import json
import sys
from types import SimpleNamespace
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from pipecat.frames.frames import EndFrame, InputAudioRawFrame, InterruptionFrame, OutputAudioRawFrame

from nv_agent.prompt import build_system_prompt
from nv_agent.serializer import BridgeFrameSerializer
from nv_agent.tools import TOOL_SPECS, CallSession, GatewayClient, Tools

SERVICES = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(SERVICES / "legacy_dispatch"), str(SERVICES / "gateway")]

from gateway.config import Settings  # noqa: E402
from gateway.main import create_app as create_gateway  # noqa: E402
from nv_dispatch.main import Chaos, create_app as create_legacy  # noqa: E402

@pytest_asyncio.fixture
async def tools(tmp_path):
    legacy = create_legacy(db_path=":memory:", chaos=Chaos(seed=3), api_key="k")
    gw_app = create_gateway(
        Settings(legacy_base_url="http://legacy", legacy_api_key="k", legacy_backoff_base_s=0,
                 pricebook_path=str(SERVICES / "legacy_dispatch/data/pricebook.csv"),
                 database_url=f"sqlite+aiosqlite:///{tmp_path}/gw.db", api_token="t", slot_signing_key="s"),
        legacy_transport=httpx.ASGITransport(app=legacy),
    )
    ctx = gw_app.router.lifespan_context(gw_app)
    await ctx.__aenter__()
    gateway = GatewayClient("http://gw", "t", transport=httpx.ASGITransport(app=gw_app))
    session = CallSession(call_id="call-test-1", caller="+1 (512) 555-0001")
    yield Tools(gateway, session), legacy
    await gateway.aclose()
    await ctx.__aexit__(None, None, None)


async def test_every_spec_has_an_implementation():
    t = Tools(GatewayClient("http://x", "t"), CallSession("c"))
    for spec in TOOL_SPECS:
        assert callable(getattr(t, spec["name"], None)), spec["name"]
        assert set(spec["required"]) <= set(spec["properties"])


async def test_booking_flow_through_the_real_gateway(tools):
    t, legacy = tools
    area = await t.run("check_service_area", {"zip": "78727"})
    assert area["served"] is True
    avail = await t.run("check_availability", {"service": "ac_repair", "zip": "78727"})
    slot = avail["slots"][0]["slot_id"]
    args = {"slot_id": slot, "service": "ac_repair", "problem_summary": "AC blowing warm air",
            "name": "Test Caller", "phone": "512-555-0001", "address": "120 Pecan St", "zip": "78727"}
    first = await t.run("book_appointment", args)
    again = await t.run("book_appointment", args)  # the model repeats the tool call
    assert first["booking_id"] == again["booking_id"]
    assert len(legacy.state.db.query("SELECT * FROM JOB WHERE CUST_ID = 'C100001'")) == 1
    assert first["booking_id"] in first["confirmation_read_back"]


async def test_hallucinated_slot_is_rejected(tools):
    t, _ = tools
    result = await t.run("book_appointment", {
        "slot_id": "made-up-slot", "service": "ac_repair", "problem_summary": "x" * 10, "name": "A B",
        "phone": "5125550001", "address": "1 Main St", "zip": "78727"})
    assert result["error"] == "invalid_slot"


async def test_emergency_sets_transfer_even_if_gateway_is_down():
    session = CallSession("c-down", caller="5125550001")
    t = Tools(GatewayClient("http://127.0.0.1:9", "t", timeout_s=0.5), session)
    result = await t.run("escalate_emergency", {"zip": "78727", "reason": "gas smell in kitchen"})
    assert result["status"] == "transferring" and "on-call" in result["say"]
    assert session.ending and session.end_action["target"] == "oncall"


async def test_gateway_down_tells_agent_to_offer_callback():
    t = Tools(GatewayClient("http://127.0.0.1:9", "t", timeout_s=0.5), CallSession("c"))
    result = await t.run("check_availability", {"service": "ac_repair", "zip": "78727"})
    assert result["fallback"] == "offer_callback"


async def test_unknown_tool_and_bad_args_do_not_crash():
    t = Tools(GatewayClient("http://x", "t"), CallSession("c"))
    assert (await t.run("delete_database", {}))["error"] == "unknown_tool"
    assert (await t.run("check_service_area", {"zipcode": "1"}))["error"] == "bad_arguments"


async def test_serializer_round_trip_and_end_action():
    session = CallSession("c", caller=None)
    s = BridgeFrameSerializer(session)
    await s.setup(SimpleNamespace(audio_in_sample_rate=8000))  # setup only reads the pipeline's input rate
    frame = await s.deserialize(b"\x01\x00" * 160)
    assert isinstance(frame, InputAudioRawFrame) and frame.sample_rate == 8000 and len(frame.audio) == 320
    out = await s.serialize(OutputAudioRawFrame(audio=b"\x00\x00" * 160, sample_rate=8000, num_channels=1))
    assert isinstance(out, bytes) and len(out) == 320
    assert json.loads(await s.serialize(InterruptionFrame())) == {"type": "clear"}
    session.end_action = {"type": "transfer", "target": "oncall", "number": "+15125559000"}
    assert json.loads(await s.serialize(EndFrame()))["target"] == "oncall"
    assert await s.serialize(EndFrame()) is None  # only once


async def test_prompt_includes_caller_id_and_safety_rules():
    p = build_system_prompt("5125550001")
    assert "5125550001" in p and "911" in p and "escalate_emergency" in p
    assert "ask for their number" in build_system_prompt(None)


def test_missing_keys_hand_call_to_a_person(monkeypatch):
    for k in ["DEEPGRAM_API_KEY", "OPENAI_API_KEY", "CARTESIA_API_KEY"]:
        monkeypatch.delenv(k, raising=False)
    from nv_agent.server import app

    with TestClient(app) as client:
        assert client.get("/readyz").json()["ready"] is False
        with client.websocket_connect("/ws") as ws:
            ws.send_text(json.dumps({"type": "start", "call_id": "c1", "caller": "5125550001"}))
            msg = json.loads(ws.receive_text())
    assert msg == {"type": "transfer", "target": "dispatcher", "reason": "agent_not_configured"}


async def test_life_safety_line_is_guaranteed_by_code():
    gw = GatewayClient("http://127.0.0.1:9", "t", timeout_s=0.5)
    gas = await Tools(gw, CallSession("c1")).run("escalate_emergency", {"zip": "77024", "reason": "Gas smell by furnace"})
    cold = await Tools(gw, CallSession("c2")).run("escalate_emergency", {"zip": "77024", "reason": "No heat, elderly mother"})
    assert "911" in gas["say"] and "on-call" in gas["say"]
    assert "911" not in cold["say"]


async def test_optional_fields_accept_null_from_strict_providers():
    spec = next(s for s in TOOL_SPECS if s["name"] == "request_callback")
    assert spec["properties"]["name"]["type"] == ["string", "null"]
    assert spec["properties"]["phone"]["type"] == "string"  # required stays strict
    t = Tools(GatewayClient("http://127.0.0.1:9", "t", timeout_s=0.5), CallSession("c"))
    result = await t.run("request_callback", {"phone": "5125550199", "reason": "AC out", "name": None, "zip": None})
    assert result.get("error") != "bad_arguments"
