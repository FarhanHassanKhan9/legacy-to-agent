"""The agent's tools: plain async functions over the integration gateway.

Nothing here depends on Pipecat, so the same tools run inside the voice pipeline
and inside the text-only eval harness.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx

log = logging.getLogger("agent.tools")

SERVICES = ["ac_repair", "heating_repair", "hvac_maintenance", "plumbing_repair", "drain_cleaning",
            "water_heater", "electrical_repair"]

UNAVAILABLE = {
    "error": "dispatch_unavailable",
    "message": "The scheduling system is not responding. Offer the caller a callback.",
    "fallback": "offer_callback",
}


@dataclass
class CallSession:
    call_id: str
    caller: str | None = None
    # Set by transfer/hangup tools; the transport turns it into a control message at the end of the call.
    end_action: dict[str, Any] = field(default_factory=lambda: {"type": "hangup"})
    ending: bool = False
    tool_log: list[dict[str, Any]] = field(default_factory=list)
    started: float = field(default_factory=time.monotonic)

    @property
    def outcome(self) -> str:
        """The call's outcome in the gateway's vocabulary."""
        if self.end_action.get("type") == "transfer":
            return f"transfer_{self.end_action.get('target', 'dispatcher')}"
        return "hangup"


def _digits(phone: str | None) -> str | None:
    if not phone:
        return None
    d = re.sub(r"\D", "", phone)
    return d[-10:] if len(d) >= 10 else None


class GatewayClient:
    def __init__(self, base_url: str, token: str, *, timeout_s: float = 8.0,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = httpx.AsyncClient(base_url=base_url, timeout=timeout_s, transport=transport,
                                       headers={"Authorization": f"Bearer {token}"})

    async def aclose(self) -> None:
        await self._http.aclose()

    async def call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        """Returns the gateway's JSON. Its errors are already written for the agent to act on."""
        try:
            resp = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            log.warning("gateway unreachable: %s", type(exc).__name__)
            return dict(UNAVAILABLE)
        try:
            body = resp.json()
        except ValueError:
            return dict(UNAVAILABLE)
        if resp.status_code >= 400 and "error" not in body:
            body = {"error": "request_failed", "message": str(body.get("detail", "Request failed."))}
        return body


# One definition per tool: name, description, JSON-schema properties, required fields.
TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "check_service_area",
        "description": "Check whether Northvale serves a ZIP code, and which branch covers it.",
        "properties": {"zip": {"type": "string", "description": "5-digit US ZIP code"}},
        "required": ["zip"],
    },
    {
        "name": "get_quote",
        "description": "Get the diagnostic fee and typical price range for a service in a ZIP code.",
        "properties": {
            "service": {"type": "string", "enum": SERVICES},
            "zip": {"type": "string", "description": "5-digit US ZIP code"},
        },
        "required": ["service", "zip"],
    },
    {
        "name": "check_availability",
        "description": "Find bookable appointment windows. Returns slot_ids to use with book_appointment.",
        "properties": {
            "service": {"type": "string", "enum": SERVICES},
            "zip": {"type": "string", "description": "5-digit US ZIP code"},
            "start_date": {"type": "string", "description": "Earliest date wanted, YYYY-MM-DD. Omit for tomorrow."},
        },
        "required": ["service", "zip"],
    },
    {
        "name": "book_appointment",
        "description": "Book a visit. Only call after the caller has confirmed the day, window and address.",
        "properties": {
            "slot_id": {"type": "string", "description": "A slot_id returned by check_availability"},
            "service": {"type": "string", "enum": SERVICES},
            "problem_summary": {"type": "string", "description": "One or two sentences on the problem"},
            "name": {"type": "string", "description": "Caller's full name"},
            "phone": {"type": "string", "description": "Best callback number"},
            "address": {"type": "string", "description": "Street address of the service location"},
            "city": {"type": "string"},
            "zip": {"type": "string", "description": "5-digit ZIP of the service location"},
            "urgent": {"type": "boolean", "description": "True if the caller needs it soon but it is not an emergency"},
        },
        "required": ["slot_id", "service", "problem_summary", "name", "phone", "address", "zip"],
    },
    {
        "name": "find_my_bookings",
        "description": "List the caller's upcoming bookings by phone number.",
        "properties": {"phone": {"type": "string"}},
        "required": ["phone"],
    },
    {
        "name": "cancel_booking",
        "description": "Cancel a booking. Only after the caller confirms which one.",
        "properties": {"booking_id": {"type": "string"}, "phone": {"type": "string"}},
        "required": ["booking_id", "phone"],
    },
    {
        "name": "escalate_emergency",
        "description": "Emergency: transfer the caller to the on-call technician for their area immediately.",
        "properties": {
            "zip": {"type": "string", "description": "5-digit ZIP code"},
            "reason": {"type": "string", "description": "What the emergency is"},
        },
        "required": ["zip", "reason"],
    },
    {
        "name": "request_callback",
        "description": "Queue a callback from a human dispatcher (use when the scheduling system is down).",
        "properties": {
            "phone": {"type": "string"},
            "name": {"type": "string"},
            "zip": {"type": "string"},
            "reason": {"type": "string"},
        },
        "required": ["phone", "reason"],
    },
    {
        "name": "transfer_to_dispatcher",
        "description": "Transfer the caller to a human dispatcher.",
        "properties": {"reason": {"type": "string"}},
        "required": ["reason"],
    },
    {
        "name": "end_call",
        "description": "Hang up after you have said goodbye.",
        "properties": {},
        "required": [],
    },
]

# Models often send null for an optional field they have no value for. Strict providers (Groq) reject
# that unless the schema allows it, so every optional property also accepts null.
for _spec in TOOL_SPECS:
    for _name, _prop in _spec["properties"].items():
        if _name not in _spec["required"] and isinstance(_prop.get("type"), str):
            _prop["type"] = [_prop["type"], "null"]

# What the agent says, word for word, when a tool ends the call. Not left to the model.
SAFETY_LINE = "If you smell gas or smoke, please leave the house now and call 911 from outside. "
LIFE_SAFETY = re.compile(r"\bgas\b|carbon monoxide|\bco\b|smoke|fire|burning|spark", re.IGNORECASE)
CLOSING_LINES = {
    "oncall": "I'm connecting you to our on-call technician right now. Please stay on the line.",
    "dispatcher": "Let me connect you with one of our dispatchers. One moment, please.",
}


class Tools:
    def __init__(self, gateway: GatewayClient, session: CallSession) -> None:
        self.gw = gateway
        self.session = session

    async def run(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        fn = getattr(self, name, None)
        if name not in {s["name"] for s in TOOL_SPECS} or fn is None:
            return {"error": "unknown_tool", "message": f"No tool named {name}."}
        args = {k: v for k, v in args.items() if v is not None}  # null = "not given": use the default
        try:
            result = await fn(**args)
        except TypeError as exc:
            result = {"error": "bad_arguments", "message": str(exc)}
        self.session.tool_log.append({"tool": name, "args": args, "result": result})
        return result

    async def check_service_area(self, zip: str) -> dict[str, Any]:
        return await self.gw.call("GET", f"/v1/service-area/{zip}")

    async def get_quote(self, service: str, zip: str) -> dict[str, Any]:
        return await self.gw.call("GET", "/v1/quote", params={"service": service, "zip": zip})

    async def check_availability(self, service: str, zip: str, start_date: str | None = None) -> dict[str, Any]:
        params = {"service": service, "zip": zip, "days": 5, "limit": 4}
        if start_date:
            params["start"] = start_date
        return await self.gw.call("GET", "/v1/availability", params=params)

    async def book_appointment(self, slot_id: str, service: str, problem_summary: str, name: str, phone: str,
                               address: str, zip: str, city: str = "", urgent: bool = False) -> dict[str, Any]:
        phone10 = _digits(phone) or _digits(self.session.caller)
        if not phone10:
            return {"error": "bad_phone", "message": "Ask the caller for a 10-digit phone number."}
        # Same call + same slot = same key, so a repeated tool call can never book twice.
        key = hashlib.sha256(f"{self.session.call_id}|{slot_id}".encode()).hexdigest()[:40]
        body = {
            "call_id": self.session.call_id, "slot_id": slot_id, "service": service,
            "problem_summary": problem_summary, "priority": "urgent" if urgent else "routine",
            "customer": {"phone": phone10, "name": name, "address": address, "city": city, "zip": zip},
        }
        return await self.gw.call("POST", "/v1/bookings", json=body, headers={"Idempotency-Key": key})

    async def find_my_bookings(self, phone: str) -> dict[str, Any]:
        return await self.gw.call("GET", "/v1/bookings", params={"phone": _digits(phone) or phone})

    async def cancel_booking(self, booking_id: str, phone: str) -> dict[str, Any]:
        return await self.gw.call("POST", f"/v1/bookings/{booking_id}/cancel",
                                  params={"phone": _digits(phone) or phone, "call_id": self.session.call_id})

    async def escalate_emergency(self, zip: str, reason: str) -> dict[str, Any]:
        result = await self.gw.call("POST", "/v1/escalations", json={
            "call_id": self.session.call_id, "zip": zip, "phone": _digits(self.session.caller) or "0000000000",
            "reason": reason,
        })
        # Even if the gateway is down, an emergency still goes to a person: the PBX routes "oncall".
        self.session.end_action = {"type": "transfer", "target": "oncall", "number": result.get("transfer_to")}
        self.session.ending = True
        # Life-safety advice is guaranteed by code, not left to the model remembering its prompt.
        safety = SAFETY_LINE if LIFE_SAFETY.search(reason) else ""
        return {"status": "transferring", "say": safety + CLOSING_LINES["oncall"]}

    async def request_callback(self, phone: str, reason: str, name: str | None = None,
                               zip: str | None = None) -> dict[str, Any]:
        body = {"call_id": self.session.call_id, "phone": _digits(phone) or phone, "reason": reason,
                "name": name, "zip": zip}
        return await self.gw.call("POST", "/v1/callbacks", json=body)

    async def transfer_to_dispatcher(self, reason: str) -> dict[str, Any]:
        self.session.end_action = {"type": "transfer", "target": "dispatcher", "reason": reason}
        self.session.ending = True
        return {"status": "transferring", "say": CLOSING_LINES["dispatcher"]}

    async def end_call(self) -> dict[str, Any]:
        self.session.end_action = {"type": "hangup"}
        self.session.ending = True
        return {"status": "ending"}


async def record_call_end(gateway: GatewayClient, session: CallSession, outcome: str | None = None) -> None:
    """Best effort: the ops dashboard counts calls from these records. A failure here never affects the caller."""
    await gateway.call("POST", f"/v1/calls/{session.call_id}/end", json={
        "outcome": outcome or session.outcome,
        "duration_s": round(time.monotonic() - session.started, 1),
        "tools": [t["tool"] for t in session.tool_log][:50],
    })
