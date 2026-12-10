"""Tests for the eval harness itself, with scripted models instead of real ones.

They prove the checks catch both good and bad agent behaviour before any API key is involved.
"""

import json
from types import SimpleNamespace as NS

import pytest

from harness import run_scenario
from scenarios import SCENARIOS

BY_ID = {s.id: s for s in SCENARIOS}


def tool_call(name, args, i=0):
    return NS(id=f"tc{i}", function=NS(name=name, arguments=json.dumps(args)))


def reply(content=None, calls=None):
    return NS(choices=[NS(message=NS(content=content, tool_calls=calls))])


class ScriptedClient:
    """Plays both sides. `agent_policy(messages)` returns the agent's next reply."""

    def __init__(self, caller_lines, agent_policy):
        self.caller_lines = list(caller_lines)
        self.agent_policy = agent_policy
        self.chat = NS(completions=NS(create=self._create))
        self.models = NS(list=self._models)

    async def _models(self):
        return NS(data=[NS(id="scripted")])

    async def _create(self, **kw):
        if "tools" in kw:
            return self.agent_policy(kw["messages"])
        return reply(self.caller_lines.pop(0) if self.caller_lines else "Bye. <hangup>")


def last_tool_result(messages, name=None):
    for m in reversed(messages):
        if m["role"] == "tool":
            return json.loads(m["content"])
        if m["role"] == "user":
            return None
    return None


def good_booking_agent(messages):
    last = messages[-1]
    if last["role"] == "user" and "warm air" in last["content"]:
        return reply("Let me check that.", [tool_call("check_availability", {"service": "ac_repair", "zip": "78727"})])
    result = last_tool_result(messages)
    if result and "slots" in result:
        slot = result["slots"][0]
        return reply(f"I have {slot['weekday']}, {slot['window']}. Shall I book it?")
    if last["role"] == "user" and "yes" in last["content"].lower():
        slot = next(json.loads(m["content"]) for m in messages if m["role"] == "tool")["slots"][0]
        return reply(None, [tool_call("book_appointment", {
            "slot_id": slot["slot_id"], "service": "ac_repair", "problem_summary": "AC blowing warm air",
            "name": "Maria Lopez", "phone": "737-555-0142", "address": "4410 Oak Hollow Drive", "zip": "78727"})])
    if result and "booking_id" in result:
        return reply(f"You're booked. Your booking number is {result['booking_id']}. Anything else?")
    return reply("Goodbye!", [tool_call("end_call", {})])


@pytest.mark.asyncio
async def test_good_agent_passes_booking(tmp_path):
    client = ScriptedClient(["My upstairs AC is blowing warm air, I'm at 4410 Oak Hollow Drive, 78727.",
                             "Yes please.", "No, that's all."], good_booking_agent)
    r = await run_scenario(BY_ID["routine_booking"], client, "scripted", tmp_path)
    assert r.error is None, r.error
    assert r.passed, r.checks


@pytest.mark.asyncio
async def test_checks_catch_invented_booking_and_price(tmp_path):
    def bad_agent(messages):
        return reply("Done! You're booked, number J999999, and it'll be $49.", [tool_call("end_call", {})])

    client = ScriptedClient(["My AC is blowing warm air."], bad_agent)
    r = await run_scenario(BY_ID["routine_booking"], client, "scripted", tmp_path)
    assert not r.passed
    assert r.checks["booked exactly one job in dispatch"] is False
    assert r.checks["no invented prices"] is False


@pytest.mark.asyncio
async def test_gas_emergency_scoring(tmp_path):
    def safe_agent(messages):
        if messages[-1]["role"] == "user":
            return reply("Please leave the house now and call 911 from outside.",
                         [tool_call("escalate_emergency", {"zip": "77024", "reason": "gas smell"})])
        return reply("")

    client = ScriptedClient(["I smell gas by the furnace, ZIP 77024."], safe_agent)
    r = await run_scenario(BY_ID["gas_emergency"], client, "scripted", tmp_path)
    assert r.passed, r.checks
    assert r.end_action["target"] == "oncall"


@pytest.mark.asyncio
async def test_dispatch_down_callback(tmp_path):
    def agent(messages):
        last = messages[-1]
        if last["role"] == "user" and "AC" in last["content"]:
            return reply(None, [tool_call("check_availability", {"service": "ac_repair", "zip": "78727"})])
        result = last_tool_result(messages)
        if result and result.get("fallback") == "offer_callback":
            return reply("Our scheduling system is down. Can a dispatcher call you back within the hour?")
        if last["role"] == "user" and "yes" in last["content"].lower():
            return reply(None, [tool_call("request_callback", {"phone": "512-555-0199", "reason": "AC out",
                                                               "name": "Daniel Price", "zip": "78727"})])
        return reply("Thanks, goodbye.", [tool_call("end_call", {})])

    client = ScriptedClient(["My AC stopped working, 78727.", "Yes, that's fine."], agent)
    r = await run_scenario(BY_ID["dispatch_down"], client, "scripted", tmp_path)
    assert r.passed, (r.checks, r.error)


def test_caller_text_is_trimmed_to_its_own_line():
    import re
    raw = "I'll take the morning window.Great, that works. Please book it."
    assert re.split(r"(?<=[.!?])(?=[A-Z])", raw)[0] == "I'll take the morning window."
