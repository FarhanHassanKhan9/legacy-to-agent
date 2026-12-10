"""Telephony bridge: connects Asterisk AudioSocket calls to the voice agent.

Call flow:

1. The dialplan asks ``GET /calls/new?caller=...`` for a call id (and so tells us the caller ID,
   which AudioSocket itself does not carry).
2. The dialplan runs ``AudioSocket(<call id>, bridge:9092)``. We open a WebSocket to the agent
   and pump audio both ways: caller audio straight through, agent audio paced out in 20 ms frames.
3. The agent ends the call with a control message: ``hangup`` or ``transfer``. We let the queued
   audio finish playing, then hang up the AudioSocket.
4. The dialplan asks ``GET /calls/<id>/next`` and acts on the answer: hang up, transfer to on-call,
   or hand the caller to a human dispatcher.

If the agent can't be reached or drops mid-call, the answer is ``agent_failed`` and the dialplan
sends the caller to a person. A broken AI should cost a transfer, never a lost call.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx
import websockets
from fastapi import FastAPI, Query
from fastapi.responses import PlainTextResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

from . import audiosocket as aso

log = logging.getLogger("bridge")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

CALLS = Counter("bridge_calls_total", "Calls handled, by how they ended", ["next_action"])
ACTIVE = Gauge("bridge_active_calls", "Calls currently connected to the agent")
AGENT_CONNECT_FAILURES = Counter("bridge_agent_connect_failures_total", "Agent WebSocket connections that failed")
FRAMES_IN = Counter("bridge_audio_frames_in_total", "Audio frames received from the PBX")
FRAMES_OUT = Counter("bridge_audio_frames_out_total", "Audio frames sent to the PBX")
CALL_SECONDS = Histogram("bridge_call_seconds", "Call duration on the agent", buckets=(5, 15, 30, 60, 120, 300, 600))

VALID_TRANSFERS = {"oncall", "dispatcher"}
_background: set[asyncio.Task] = set()  # keeps fire-and-forget reports alive until they finish


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


@dataclass
class Settings:
    agent_ws_url: str = os.getenv("AGENT_WS_URL", "ws://agent:7860/ws")
    audiosocket_host: str = os.getenv("AUDIOSOCKET_HOST", "0.0.0.0")
    audiosocket_port: int = int(os.getenv("AUDIOSOCKET_PORT", "9092"))
    agent_connect_timeout_s: float = float(os.getenv("AGENT_CONNECT_TIMEOUT_S", "3"))
    max_call_seconds: float = float(os.getenv("MAX_CALL_SECONDS", "900"))
    # Optional: lets the ops dashboard count calls the agent never got to handle.
    gateway_url: str = os.getenv("GATEWAY_URL", "")
    gateway_token: str = os.getenv("GATEWAY_API_TOKEN", "")


@dataclass
class Call:
    id: str
    caller: str
    created: float = field(default_factory=time.monotonic)
    next_action: str = "hangup"
    transfer_number: str | None = None


class CallRegistry:
    def __init__(self, ttl_s: float = 3600) -> None:
        self._calls: dict[str, Call] = {}
        self.ttl_s = ttl_s

    def new(self, caller: str) -> Call:
        self._expire()
        call = Call(id=str(uuid.uuid4()), caller=caller)
        self._calls[call.id] = call
        return call

    def get_or_create(self, call_id: str) -> Call:
        if call_id not in self._calls:
            self._calls[call_id] = Call(id=call_id, caller="")
        return self._calls[call_id]

    def pop(self, call_id: str) -> Call | None:
        return self._calls.pop(call_id, None)

    def _expire(self) -> None:
        cutoff = time.monotonic() - self.ttl_s
        for cid in [c for c, v in self._calls.items() if v.created < cutoff]:
            del self._calls[cid]


class Playout:
    """Buffers agent audio and plays it to the PBX in steady 20 ms frames."""

    def __init__(self, writer: asyncio.StreamWriter) -> None:
        self.writer = writer
        self.buffer = bytearray()
        self.finish_requested = False
        self.done = asyncio.Event()

    def add(self, pcm: bytes) -> None:
        self.buffer.extend(pcm)

    def clear(self) -> None:
        """The caller interrupted: drop whatever the agent had queued to say."""
        self.buffer.clear()

    async def run(self) -> None:
        next_tick = time.monotonic()
        while True:
            if len(self.buffer) >= aso.FRAME_BYTES or (self.buffer and self.finish_requested):
                chunk = bytes(self.buffer[: aso.FRAME_BYTES]).ljust(aso.FRAME_BYTES, b"\x00")
                del self.buffer[: aso.FRAME_BYTES]
                self.writer.write(aso.encode_audio(chunk))
                await self.writer.drain()
                FRAMES_OUT.inc()
            elif self.finish_requested:
                self.done.set()
                return
            next_tick += aso.FRAME_SECONDS
            await asyncio.sleep(max(0.0, next_tick - time.monotonic()))
            if time.monotonic() - next_tick > 0.5:  # fell far behind (e.g. a stall): resync
                next_tick = time.monotonic()


async def handle_call(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, registry: CallRegistry,
                      settings: Settings) -> None:
    first = await aso.read_message(reader)
    if first is None or first.kind != aso.KIND_UUID:
        log.warning("audiosocket connection without a UUID; closing")
        writer.close()
        return
    call = registry.get_or_create(aso.parse_uuid(first.payload))
    started = time.monotonic()
    log.info("call %s connected", call.id)

    try:
        ws = await asyncio.wait_for(websockets.connect(settings.agent_ws_url, max_size=None),
                                    settings.agent_connect_timeout_s)
    except Exception as exc:  # noqa: BLE001 - any failure here means "send to a human"
        AGENT_CONNECT_FAILURES.inc()
        log.error("call %s: agent unreachable (%s); routing to a person", call.id, exc)
        call.next_action = "agent_failed"
        CALLS.labels(call.next_action).inc()
        _spawn(report_agent_failure(settings, call.id, 0.0))
        writer.write(aso.encode_hangup())
        await writer.drain()
        writer.close()
        return

    ACTIVE.inc()
    playout = Playout(writer)
    agent_finished = False

    async def pbx_to_agent() -> None:
        while True:
            msg = await aso.read_message(reader)
            if msg is None or msg.kind == aso.KIND_HANGUP:
                return
            if msg.kind == aso.KIND_AUDIO:
                FRAMES_IN.inc()
                await ws.send(msg.payload)
            elif msg.kind == aso.KIND_DTMF:
                await ws.send(json.dumps({"type": "dtmf", "digit": msg.payload.decode(errors="ignore")}))
            elif msg.kind == aso.KIND_ERROR:
                log.warning("call %s: PBX reported an error", call.id)
                return

    async def agent_to_pbx() -> None:
        nonlocal agent_finished
        async for message in ws:
            if isinstance(message, bytes):
                playout.add(message)
                continue
            try:
                ctrl = json.loads(message)
            except json.JSONDecodeError:
                continue
            kind = ctrl.get("type")
            if kind == "clear":
                playout.clear()
            elif kind == "transfer" and ctrl.get("target") in VALID_TRANSFERS:
                call.next_action = f"transfer_{ctrl['target']}"
                call.transfer_number = ctrl.get("number")
                agent_finished = True
                playout.finish_requested = True
                return
            elif kind == "hangup":
                call.next_action = "hangup"
                agent_finished = True
                playout.finish_requested = True
                return

    await ws.send(json.dumps({"type": "start", "call_id": call.id, "caller": call.caller}))
    tasks = {
        "pbx": asyncio.create_task(pbx_to_agent()),
        "agent": asyncio.create_task(agent_to_pbx()),
        "playout": asyncio.create_task(playout.run()),
    }
    try:
        done, _ = await asyncio.wait(
            {tasks["pbx"], tasks["agent"]}, timeout=settings.max_call_seconds, return_when=asyncio.FIRST_COMPLETED
        )
        if tasks["agent"] in done and agent_finished:
            # Let the agent's last words ("connecting you now") finish before we hand the call back.
            drained = asyncio.create_task(playout.done.wait())
            await asyncio.wait({drained, tasks["pbx"]}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
            drained.cancel()
        elif tasks["agent"] in done:
            log.error("call %s: agent dropped mid-call; routing to a person", call.id)
            call.next_action = "agent_failed"
        elif not done:
            log.warning("call %s: hit max call length", call.id)
            call.next_action = "transfer_dispatcher"
    finally:
        for t in tasks.values():
            t.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        try:
            await ws.send(json.dumps({"type": "stop"}))
        except Exception:  # noqa: BLE001
            pass
        await ws.close()
        try:
            writer.write(aso.encode_hangup())
            await writer.drain()
        except (ConnectionError, RuntimeError):
            pass  # caller already hung up
        writer.close()
        ACTIVE.dec()
        CALLS.labels(call.next_action).inc()
        CALL_SECONDS.observe(time.monotonic() - started)
        if call.next_action == "agent_failed":
            _spawn(report_agent_failure(settings, call.id, time.monotonic() - started))
        log.info("call %s ended: next=%s", call.id, call.next_action)


async def report_agent_failure(settings: Settings, call_id: str, duration_s: float) -> None:
    """Best effort: record the failed call with the gateway. Never blocks or breaks call handling."""
    if not settings.gateway_url:
        return
    try:
        async with httpx.AsyncClient(timeout=2) as http:
            await http.post(f"{settings.gateway_url}/v1/calls/{call_id}/end",
                            headers={"Authorization": f"Bearer {settings.gateway_token}"},
                            json={"outcome": "agent_failed", "duration_s": round(duration_s, 1)})
    except httpx.HTTPError as exc:
        log.warning("could not record failed call %s with gateway: %s", call_id, type(exc).__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    registry = CallRegistry()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        server = await asyncio.start_server(
            lambda r, w: handle_call(r, w, registry, settings), settings.audiosocket_host, settings.audiosocket_port
        )
        app.state.audiosocket = server
        log.info("AudioSocket listening on %s:%s", settings.audiosocket_host, settings.audiosocket_port)
        yield
        server.close()
        await server.wait_closed()

    app = FastAPI(title="Northvale telephony bridge", lifespan=lifespan)
    app.state.registry = registry

    @app.get("/calls/new", response_class=PlainTextResponse)
    async def new_call(caller: str = Query(default="")) -> str:
        return registry.new(caller).id

    @app.get("/calls/{call_id}/next", response_class=PlainTextResponse)
    async def next_action(call_id: str) -> str:
        call = registry.pop(call_id)
        return call.next_action if call else "agent_failed"

    @app.get("/healthz")
    async def healthz() -> dict:
        return {"ok": True}

    @app.get("/metrics")
    async def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
