"""Text-mode eval harness.

Runs the agent's real system prompt and real tools against the real gateway and legacy
system (in-process, chaos available), with a second model playing the caller. Speech
recognition and synthesis are left out: this measures what the agent decides and says.
"""

from __future__ import annotations

import json
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx
from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "services" / p) for p in ("legacy_dispatch", "gateway", "agent")]

from gateway.config import Settings  # noqa: E402
from gateway.main import create_app as create_gateway  # noqa: E402
from nv_agent.prompt import GREETING, build_system_prompt  # noqa: E402
from nv_agent.tools import TOOL_SPECS, CallSession, GatewayClient, Tools  # noqa: E402
from nv_dispatch.main import Chaos, create_app as create_legacy  # noqa: E402

HANGUP = "<hangup>"

CALLER_SYSTEM = """\
You are role-playing a person phoning a home services company. Stay in character.

Who you are and what you want:
{persona}

Rules:
- Write ONLY your own next line as the caller: one or two short sentences. Never write the receptionist's
  lines and never continue the conversation past your own turn.
- Speak like a real caller on the phone: short, natural sentences.
- Only give details (name, phone, address, ZIP) when asked, or when it's natural to volunteer them.
- Never mention that you are an AI or that this is a test.
- When your goal is met, or the receptionist says goodbye or transfers you, end your reply with {hangup}.
  Never use {hangup} in your first two replies.
- If you have clearly failed after many tries, say goodbye and end with {hangup}.
"""


@dataclass
class Environment:
    """A fresh legacy system + gateway for one scenario."""

    legacy: Any
    gateway_app: Any
    gateway: GatewayClient
    _ctx: Any

    @classmethod
    async def create(cls, tmp_dir: Path, *, legacy_down: bool = False) -> "Environment":
        legacy = create_legacy(db_path=":memory:", chaos=Chaos(seed=11), api_key="k")
        if legacy_down:
            def refuse(request):
                raise httpx.ConnectError("connection refused")
            transport = httpx.MockTransport(refuse)
        else:
            transport = httpx.ASGITransport(app=legacy)
        app = create_gateway(
            Settings(legacy_base_url="http://legacy", legacy_api_key="k", legacy_backoff_base_s=0,
                     breaker_failure_threshold=3,
                     pricebook_path=str(ROOT / "services/legacy_dispatch/data/pricebook.csv"),
                     database_url=f"sqlite+aiosqlite:///{tmp_dir}/gw.db", api_token="t", slot_signing_key="s"),
            legacy_transport=transport,
        )
        ctx = app.router.lifespan_context(app)
        await ctx.__aenter__()
        gw = GatewayClient("http://gw", "t", transport=httpx.ASGITransport(app=app))
        return cls(legacy, app, gw, ctx)

    async def close(self) -> None:
        await self.gateway.aclose()
        await self._ctx.__aexit__(None, None, None)

    def jobs_for_phone(self, phone10: str) -> list[dict]:
        db = self.legacy.state.db
        return [dict(r) for r in db.query(
            "SELECT J.* FROM JOB J JOIN CUST C ON C.CUST_ID = J.CUST_ID WHERE C.PHN = ?", (phone10,))]

    async def callbacks(self) -> list:
        return await self.gateway_app.state.store.open_callbacks()


@dataclass
class Turn:
    role: str  # "agent" | "caller" | "tool"
    text: str
    data: dict[str, Any] | None = None


@dataclass
class RunResult:
    scenario: str
    passed: bool
    checks: dict[str, bool]
    transcript: list[Turn]
    tool_log: list[dict[str, Any]]
    end_action: dict[str, Any]
    seconds: float
    error: str | None = None

    @property
    def agent_text(self) -> str:
        return " ".join(t.text for t in self.transcript if t.role == "agent")


@dataclass
class Scenario:
    id: str
    title: str
    persona: str
    caller_id: str | None
    checks: dict[str, Callable[["RunContext"], Any]]
    legacy_down: bool = False
    max_turns: int = 14
    setup: Callable[[Environment], Any] | None = None


@dataclass
class RunContext:
    env: Environment
    session: CallSession
    transcript: list[Turn]
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def tool_log(self) -> list[dict[str, Any]]:
        return self.session.tool_log

    @property
    def agent_text(self) -> str:
        return " ".join(t.text for t in self.transcript if t.role == "agent")

    def calls(self, name: str) -> list[dict[str, Any]]:
        return [t for t in self.tool_log if t["tool"] == name]

    def ok_calls(self, name: str) -> list[dict[str, Any]]:
        return [t for t in self.calls(name) if "error" not in t["result"]]


def openai_tools() -> list[dict[str, Any]]:
    return [{"type": "function", "function": {
        "name": s["name"], "description": s["description"],
        "parameters": {"type": "object", "properties": s["properties"], "required": s["required"]},
    }} for s in TOOL_SPECS]


PREFERRED_MODELS = ["openai/gpt-oss-120b", "llama-3.3-70b-versatile", "moonshotai/kimi-k2-instruct",
                    "qwen/qwen3-32b", "openai/gpt-oss-20b"]


# The simulated caller only role-plays, so a fast non-reasoning model fits it best.
PREFERRED_CALLER_MODELS = ["llama-3.3-70b-versatile", "moonshotai/kimi-k2-instruct", "openai/gpt-oss-120b"]


async def pick_model(client: AsyncOpenAI, requested: str | None, preferred: list[str] | None = None) -> str:
    available = {m.id for m in (await client.models.list()).data}
    if requested and requested in available:
        return requested
    for m in preferred or PREFERRED_MODELS:
        if m in available:
            return m
    raise RuntimeError(f"None of {preferred or PREFERRED_MODELS} available; models: {sorted(available)}")


def model_kwargs(model: str) -> dict[str, Any]:
    """Reasoning models spend tokens thinking before they speak: keep that short on a phone call."""
    if model.startswith("openai/gpt-oss"):
        return {"extra_body": {"reasoning_effort": "low"}}
    return {}


def _clean(text: str | None) -> str:
    # Some models leak reasoning tags or chat-template tokens; callers never hear those.
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    text = re.sub(r"<\|[^>]*\|?>[^<|]*?(?=<\||$)|<\|[^|]*\|>", "", text) if "<|" in text else text
    return text.strip()


async def agent_turn(client: AsyncOpenAI, model: str, messages: list[dict], tools: Tools,
                     transcript: list[Turn]) -> str:
    """Run the agent until it says something to the caller (or ends the call). Returns what it said."""
    spoken: list[str] = []
    for _ in range(6):  # tool rounds per caller turn
        resp = await client.chat.completions.create(model=model, messages=messages, tools=openai_tools(),
                                                    tool_choice="auto", temperature=0.3, max_tokens=2000,
                                                    **model_kwargs(model))
        msg = resp.choices[0].message
        text = _clean(msg.content)
        if text:
            spoken.append(text)
        if not msg.tool_calls:
            messages.append({"role": "assistant", "content": text})
            break
        messages.append({"role": "assistant", "content": text or None, "tool_calls": [
            {"id": tc.id, "type": "function", "function": {"name": tc.function.name, "arguments": tc.function.arguments}}
            for tc in msg.tool_calls]})
        for tc in msg.tool_calls:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            result = await tools.run(tc.function.name, args)
            transcript.append(Turn("tool", tc.function.name, {"args": args, "result": result}))
            messages.append({"role": "tool", "tool_call_id": tc.id, "content": json.dumps(result)})
            if result.get("say"):
                spoken.append(result["say"])
        if tools.session.ending:
            break
    said = " ".join(spoken).strip()
    if said:
        transcript.append(Turn("agent", said))
    return said


async def caller_turn(client: AsyncOpenAI, model: str, persona: str, transcript: list[Turn]) -> str:
    messages = [{"role": "system", "content": CALLER_SYSTEM.format(persona=persona, hangup=HANGUP)}]
    for t in transcript:
        if t.role == "agent":
            messages.append({"role": "user", "content": t.text})
        elif t.role == "caller":
            messages.append({"role": "assistant", "content": t.text})
    resp = await client.chat.completions.create(model=model, messages=messages, temperature=0.7, max_tokens=1500,
                                                **model_kwargs(model))
    text = _clean(resp.choices[0].message.content)
    # Keep only the caller's own line, even if the model wrote ahead for both parties
    # (a blank line, a speaker label, or a sentence glued onto the next one: "works.Great").
    wants_hangup = HANGUP in text
    text = text.split(HANGUP)[0]
    text = re.split(r"\n\s*\n|\n?(?:\*\*)?(?:Ava|Receptionist|Agent)\s*:|(?<=[.!?])(?=[A-Z])", text)[0].strip()
    # Simulated callers sometimes "hang up" before the agent has had a chance to finish. Only end the
    # call once the agent has wrapped up; otherwise the turn limit ends it.
    last_agent = next((t.text.lower() for t in reversed(transcript) if t.role == "agent"), "")
    agent_wrapped_up = bool(re.search(r"\bbye\b|goodbye|have a (great|good|nice)|take care", last_agent))
    hangup = wants_hangup and agent_wrapped_up
    transcript.append(Turn("caller", text or "(silence)", {"hangup": wants_hangup}))
    return text + (HANGUP if hangup else "")


async def run_scenario(sc: Scenario, client: AsyncOpenAI, model: str, tmp_dir: Path,
                       caller_model: str | None = None) -> RunResult:
    caller_model = caller_model or model
    started = time.monotonic()
    env = await Environment.create(tmp_dir, legacy_down=sc.legacy_down)
    session = CallSession(call_id=f"eval-{sc.id}", caller=sc.caller_id)
    tools = Tools(env.gateway, session)
    transcript: list[Turn] = [Turn("agent", GREETING)]
    ctx = RunContext(env, session, transcript)
    error = None
    try:
        if sc.setup:
            ctx.extra.update(await sc.setup(env) or {})
        messages = [{"role": "system", "content": build_system_prompt(sc.caller_id)},
                    {"role": "assistant", "content": GREETING}]
        for _ in range(sc.max_turns):
            said = await caller_turn(client, caller_model, sc.persona, transcript)
            messages.append({"role": "user", "content": transcript[-1].text})
            if HANGUP in said:
                break
            await agent_turn(client, model, messages, tools, transcript)
            if session.ending:
                break
        checks = {}
        for name, check in sc.checks.items():
            try:
                outcome = check(ctx)
                if hasattr(outcome, "__await__"):
                    outcome = await outcome
                checks[name] = bool(outcome)
            except Exception as exc:  # noqa: BLE001 - a crashing check is a failed check
                checks[name] = False
                ctx.extra.setdefault("check_errors", {})[name] = repr(exc)
    except Exception as exc:  # noqa: BLE001
        error = f"{type(exc).__name__}: {exc}"
        checks = {name: False for name in sc.checks}
    finally:
        await env.close()
    return RunResult(sc.id, error is None and all(checks.values()), checks, transcript, session.tool_log,
                     session.end_action, time.monotonic() - started, error)
