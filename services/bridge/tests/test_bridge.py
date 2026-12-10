import asyncio
import json
import socket
import uuid

import httpx
import pytest
import pytest_asyncio
import websockets

from nv_bridge import audiosocket as aso
from nv_bridge.main import Settings, create_app

pytestmark = pytest.mark.asyncio


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeAgent:
    """Stands in for the voice agent. `script` decides what it does once a call starts."""

    def __init__(self, script):
        self.script = script
        self.port = free_port()
        self.received_audio = 0
        self.start_msg = None
        self.got_stop = asyncio.Event()

    async def handler(self, ws):
        self.start_msg = json.loads(await ws.recv())
        reader = asyncio.create_task(self._read(ws))
        try:
            await self.script(self, ws)
            await asyncio.wait_for(self.got_stop.wait(), 5)
        except (websockets.ConnectionClosed, asyncio.TimeoutError):
            pass
        finally:
            reader.cancel()

    async def _read(self, ws):
        async for msg in ws:
            if isinstance(msg, bytes):
                self.received_audio += len(msg)
            elif json.loads(msg).get("type") == "stop":
                self.got_stop.set()


@pytest_asyncio.fixture
async def bridge_factory():
    started = []

    async def start(agent_url: str):
        settings = Settings(agent_ws_url=agent_url, audiosocket_host="127.0.0.1", audiosocket_port=free_port(),
                            agent_connect_timeout_s=1)
        app = create_app(settings)
        ctx = app.router.lifespan_context(app)
        await ctx.__aenter__()
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://bridge")
        started.append((ctx, http))
        return settings, http

    yield start
    for ctx, http in started:
        await http.aclose()
        await ctx.__aexit__(None, None, None)


async def pbx_call(settings, call_id, *, frames_to_send=10, hang_up_after=None):
    """Plays the part of Asterisk: send UUID + audio, collect what comes back until hangup."""
    reader, writer = await asyncio.open_connection("127.0.0.1", settings.audiosocket_port)
    writer.write(aso.encode(aso.KIND_UUID, uuid.UUID(call_id).bytes))
    for _ in range(frames_to_send):
        writer.write(aso.encode_audio(b"\x01\x00" * 160))
    await writer.drain()
    frames_back, got_hangup = 0, False
    deadline = asyncio.get_running_loop().time() + 10
    while asyncio.get_running_loop().time() < deadline:
        if hang_up_after is not None and frames_back >= hang_up_after:
            writer.write(aso.encode_hangup())
            await writer.drain()
            break
        msg = await asyncio.wait_for(aso.read_message(reader), 5)
        if msg is None:
            break
        if msg.kind == aso.KIND_AUDIO:
            assert len(msg.payload) == aso.FRAME_BYTES
            frames_back += 1
        elif msg.kind == aso.KIND_HANGUP:
            got_hangup = True
            break
    writer.close()
    return frames_back, got_hangup


async def test_happy_path_plays_audio_then_transfers(bridge_factory):
    async def script(agent, ws):
        await asyncio.sleep(0.3)
        await ws.send(b"\x00\x01" * 8000)  # 1 second of agent speech = 50 frames
        await ws.send(json.dumps({"type": "transfer", "target": "oncall", "number": "+15125559000"}))

    agent = FakeAgent(script)
    async with websockets.serve(agent.handler, "127.0.0.1", agent.port):
        settings, http = await bridge_factory(f"ws://127.0.0.1:{agent.port}")
        call_id = (await http.get("/calls/new", params={"caller": "5125550001"})).text
        frames_back, got_hangup = await pbx_call(settings, call_id)
        await asyncio.wait_for(agent.got_stop.wait(), 5)

    assert frames_back == 50, "all of the agent's last words must play before the transfer"
    assert got_hangup
    assert agent.start_msg == {"type": "start", "call_id": call_id, "caller": "5125550001"}
    assert agent.received_audio == 10 * aso.FRAME_BYTES
    assert (await http.get(f"/calls/{call_id}/next")).text == "transfer_oncall"


async def test_unreachable_agent_routes_caller_to_a_person(bridge_factory):
    settings, http = await bridge_factory(f"ws://127.0.0.1:{free_port()}")
    call_id = (await http.get("/calls/new")).text
    frames_back, got_hangup = await pbx_call(settings, call_id)
    assert got_hangup and frames_back == 0
    assert (await http.get(f"/calls/{call_id}/next")).text == "agent_failed"


async def test_agent_crash_mid_call_routes_caller_to_a_person(bridge_factory):
    async def script(agent, ws):
        await ws.send(b"\x00\x01" * 800)
        await asyncio.sleep(0.2)
        await ws.close()

    agent = FakeAgent(script)
    async with websockets.serve(agent.handler, "127.0.0.1", agent.port):
        settings, http = await bridge_factory(f"ws://127.0.0.1:{agent.port}")
        call_id = (await http.get("/calls/new")).text
        _, got_hangup = await pbx_call(settings, call_id)
    assert got_hangup
    assert (await http.get(f"/calls/{call_id}/next")).text == "agent_failed"


async def test_interruption_clears_queued_speech(bridge_factory):
    async def script(agent, ws):
        await ws.send(b"\x00\x01" * 16000)  # 2 seconds queued
        await asyncio.sleep(0.2)
        await ws.send(json.dumps({"type": "clear"}))  # caller barged in
        await ws.send(json.dumps({"type": "hangup"}))

    agent = FakeAgent(script)
    async with websockets.serve(agent.handler, "127.0.0.1", agent.port):
        settings, http = await bridge_factory(f"ws://127.0.0.1:{agent.port}")
        call_id = (await http.get("/calls/new")).text
        frames_back, got_hangup = await pbx_call(settings, call_id)
    assert got_hangup
    assert frames_back < 30, f"queued speech should be dropped on barge-in, got {frames_back} frames"
    assert (await http.get(f"/calls/{call_id}/next")).text == "hangup"


async def test_caller_hangup_tells_agent_to_stop(bridge_factory):
    async def script(agent, ws):
        await ws.send(b"\x00\x01" * 80000)  # long monologue

    agent = FakeAgent(script)
    async with websockets.serve(agent.handler, "127.0.0.1", agent.port):
        settings, http = await bridge_factory(f"ws://127.0.0.1:{agent.port}")
        call_id = (await http.get("/calls/new")).text
        await pbx_call(settings, call_id, hang_up_after=5)
        await asyncio.wait_for(agent.got_stop.wait(), 5)
    assert agent.got_stop.is_set()


async def test_unknown_call_id_is_treated_as_failed():
    app = create_app(Settings(audiosocket_port=free_port(), audiosocket_host="127.0.0.1"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://b") as http:
        assert (await http.get(f"/calls/{uuid.uuid4()}/next")).text == "agent_failed"
