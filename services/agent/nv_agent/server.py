"""HTTP entry point. The bridge opens one WebSocket per phone call."""

from __future__ import annotations

import json
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from loguru import logger

from .bot import run_call
from .tools import CallSession, GatewayClient, record_call_end

REQUIRED_KEYS = ["DEEPGRAM_API_KEY"]


def missing_keys() -> list[str]:
    llm = {"anthropic": "ANTHROPIC_API_KEY", "groq": "GROQ_API_KEY"}.get(os.getenv("LLM_PROVIDER", "openai"),
                                                                       "OPENAI_API_KEY")
    tts = "ELEVENLABS_API_KEY" if os.getenv("TTS_PROVIDER", "cartesia") == "elevenlabs" else "CARTESIA_API_KEY"
    return [k for k in [*REQUIRED_KEYS, llm, tts] if not os.getenv(k)]


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.gateway = GatewayClient(os.getenv("GATEWAY_URL", "http://gateway:8000"),
                                      os.getenv("GATEWAY_API_TOKEN", "dev-token"))
    if missing := missing_keys():
        logger.warning(f"missing API keys {missing}: calls will be routed to a human until they are set")
    yield
    await app.state.gateway.aclose()


app = FastAPI(title="Northvale voice agent", lifespan=lifespan)


@app.get("/healthz")
async def healthz():
    return {"ok": True}


@app.get("/readyz")
async def readyz():
    missing = missing_keys()
    return {"ready": not missing, "missing_keys": missing}


@app.websocket("/ws")
async def call(websocket: WebSocket):
    await websocket.accept()
    try:
        start = json.loads(await websocket.receive_text())
    except (WebSocketDisconnect, ValueError):
        return
    session = CallSession(call_id=start.get("call_id") or str(uuid.uuid4()), caller=start.get("caller") or None)
    if missing_keys():
        # Without keys the agent can't talk. Hand the caller to a person instead of dead air.
        await websocket.send_text(json.dumps({"type": "transfer", "target": "dispatcher", "reason": "agent_not_configured"}))
        await websocket.close()
        await record_call_end(websocket.app.state.gateway, session, "agent_failed")
        return
    await run_call(websocket, session, websocket.app.state.gateway)
