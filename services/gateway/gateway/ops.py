"""Ops view: what the AI did, what needs a human, and whether the legacy system is healthy."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from prometheus_client import REGISTRY

from .legacy_client import LEGACY_CALLS
from .store import AuditEvent, Store

DASHBOARD_HTML = (Path(__file__).parent / "static" / "ops.html").read_text()

CALL_OUTCOMES = ["hangup", "transfer_oncall", "transfer_dispatcher", "agent_failed"]


def _legacy_health() -> dict[str, Any]:
    by_outcome: Counter[str] = Counter()
    for metric in LEGACY_CALLS.collect():
        for sample in metric.samples:
            if sample.name.endswith("_total"):
                by_outcome[sample.labels["outcome"]] += sample.value
    total = sum(by_outcome.values())
    transient = sum(v for k, v in by_outcome.items() if k.startswith(("http_", "transport", "transient", "bad_xml")))
    return {
        "calls_total": int(total),
        "transient_failures": int(transient),
        "transient_failure_rate": round(transient / total, 3) if total else 0.0,
        "ghost_commits_recovered": int(REGISTRY.get_sample_value("booking_recoveries_total") or 0),
    }


async def summary(store: Store, *, hours: int, breaker_state: str, avg_ticket_usd: float) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    events = await store.events_since(now - timedelta(hours=hours))

    by_call: dict[str, list[AuditEvent]] = defaultdict(list)
    for e in events:
        by_call[e.call_id].append(e)

    ends = [e for e in events if e.action == "call.end"]

    def effective_outcome(end: AuditEvent) -> str:
        # A call the AI ended itself but that left a callback in the queue still needs a person.
        if end.outcome == "hangup" and any(e.action == "callback.create" for e in by_call[end.call_id]):
            return "callback_queued"
        return end.outcome

    outcomes = Counter(effective_outcome(e) for e in ends)
    bookings = [e for e in events if e.action == "booking.create" and e.outcome == "ok"]
    booking_failures = Counter(e.outcome for e in events if e.action == "booking.create" and e.outcome != "ok")

    hourly: list[dict[str, Any]] = []
    for h in range(hours - 1, -1, -1):
        start = (now - timedelta(hours=h)).replace(minute=0, second=0, microsecond=0)
        end = start + timedelta(hours=1)
        in_hour = [e for e in events if start <= _aware(e.ts) < end]
        hourly.append({
            "hour": start.isoformat(),
            "calls": sum(e.action == "call.end" for e in in_hour),
            "bookings": sum(e.action == "booking.create" and e.outcome == "ok" for e in in_hour),
        })

    recent = []
    for call_id, evs in sorted(by_call.items(), key=lambda kv: _aware(kv[1][-1].ts), reverse=True)[:25]:
        end = next((e for e in reversed(evs) if e.action == "call.end"), None)
        recent.append({
            "call_id": call_id,
            "last_event": _aware(evs[-1].ts).isoformat(),
            "outcome": effective_outcome(end) if end else "in_progress_or_unknown",
            "duration_s": (end.detail or {}).get("duration_s") if end else None,
            "actions": [f"{e.action}:{e.outcome}" for e in evs if e.action != "call.end"],
        })

    total_calls = len(ends)
    callbacks = await store.open_callbacks()
    return {
        "window_hours": hours,
        "generated_at": now.isoformat(),
        "calls": {
            "total": total_calls,
            "by_outcome": {o: outcomes.get(o, 0) for o in [*CALL_OUTCOMES, "callback_queued"]},
            # Handled end to end by the AI: no transfer, no callback, no failure.
            "ai_resolved_rate": round(outcomes.get("hangup", 0) / total_calls, 3) if total_calls else None,
        },
        "bookings": {
            "created": len(bookings),
            "failed_by_reason": dict(booking_failures),
            "cancelled": sum(e.action == "booking.cancel" and e.outcome == "ok" for e in events),
            "estimated_revenue_usd": round(len(bookings) * avg_ticket_usd),
            "avg_ticket_usd_assumption": avg_ticket_usd,
        },
        "escalations": sum(e.action == "escalation" for e in events),
        "callbacks_open": [
            # Staff need the full number to call back; this view is behind the ops token.
            {"callback_id": c.id, "created": _aware(c.ts).isoformat(), "phone": c.phone, "name": c.name,
             "zip": c.zip, "reason": c.reason}
            for c in callbacks
        ],
        "legacy": {"circuit": breaker_state, **_legacy_health()},
        "hourly": hourly,
        "recent_calls": recent,
    }


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
