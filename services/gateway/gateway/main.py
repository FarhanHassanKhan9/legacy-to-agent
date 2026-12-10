"""Integration gateway: the only door between the voice agent and Northvale's systems.

The agent sees a small, clean, JSON API in its own language (services, slots,
bookings). This service owns everything ugly: legacy XML, retries, exactly-once
booking, price book parsing, PII redaction and the audit trail.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import date, timedelta
from typing import Annotated

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest

from .config import Settings, get_settings
from .domain import (
    PRIORITY_CODES, SERVICES, WINDOW_LABELS, BookingIn, CallbackIn, EscalationIn, Slot, SlotTokenError,
    external_ref, from_legacy_name, normalize_phone, to_legacy_name,
)
from .legacy_client import LegacyDispatchClient, LegacyError, LegacyUnavailable
from .logging_setup import configure_logging
from .ops import CALL_OUTCOMES, DASHBOARD_HTML, summary
from .pricebook import PriceBook
from .resilience import CircuitBreaker
from .store import Store, request_fingerprint

log = logging.getLogger("gateway")


class CallEnd(BaseModel):
    outcome: str = Field(pattern="^(" + "|".join(CALL_OUTCOMES) + ")$")
    duration_s: float | None = Field(default=None, ge=0)
    tools: list[str] = Field(default_factory=list, max_length=50)


class ApiError(Exception):
    def __init__(self, status: int, error: str, message: str, **extra) -> None:
        self.status, self.error, self.message, self.extra = status, error, message, extra


def legacy_error_to_api(exc: LegacyError) -> ApiError:
    mapping = {
        "ERR-40": (422, "out_of_area", "That ZIP code is outside Northvale's service area."),
        "ERR-31": (409, "slot_taken", "That time slot was just taken. Offer the caller another one."),
        "ERR-32": (409, "slot_invalid", "That technician can no longer take this job. Offer another slot."),
        "ERR-20": (404, "not_found", "No matching record."),
    }
    status, code, msg = mapping.get(exc.code, (502, "dispatch_rejected", f"Dispatch rejected the request ({exc.code})."))
    return ApiError(status, code, msg)


def create_app(settings: Settings | None = None, legacy_transport: httpx.AsyncBaseTransport | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await app.state.store.init()
        yield
        await app.state.legacy.aclose()
        await app.state.store.close()

    app = FastAPI(title="Northvale integration gateway", version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.store = Store(settings.database_url)
    app.state.pricebook = PriceBook(settings.pricebook_path)
    app.state.legacy = LegacyDispatchClient(
        settings.legacy_base_url,
        settings.legacy_api_key,
        timeout_s=settings.legacy_timeout_s,
        max_attempts=settings.legacy_max_attempts,
        backoff_base_s=settings.legacy_backoff_base_s,
        breaker=CircuitBreaker(settings.breaker_failure_threshold, settings.breaker_reset_after_s),
        transport=legacy_transport,
    )

    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSONResponse({"error": exc.error, "message": exc.message, **exc.extra}, status_code=exc.status)

    @app.exception_handler(LegacyUnavailable)
    async def _unavailable(_: Request, exc: LegacyUnavailable):
        log.warning("legacy unavailable: %s", exc)
        return JSONResponse(
            {
                "error": "dispatch_unavailable",
                "message": "The scheduling system is not responding. Offer the caller a callback.",
                "retryable": True,
                "fallback": "offer_callback",
            },
            status_code=503,
        )

    @app.exception_handler(LegacyError)
    async def _legacy_error(request: Request, exc: LegacyError):
        return await _api_error(request, legacy_error_to_api(exc))

    def auth(authorization: Annotated[str | None, Header()] = None) -> None:
        if authorization != f"Bearer {settings.api_token}":
            raise HTTPException(status_code=401, detail="invalid token")

    def ops_auth(authorization: Annotated[str | None, Header()] = None) -> None:
        if authorization not in (f"Bearer {settings.ops_token}", f"Bearer {settings.api_token}"):
            raise HTTPException(status_code=401, detail="invalid token")

    v1 = Depends(auth)
    ops = Depends(ops_auth)
    legacy: LegacyDispatchClient = app.state.legacy
    store: Store = app.state.store
    pricebook: PriceBook = app.state.pricebook

    # ---------- ops ----------

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/readyz")
    async def readyz():
        db_ok = await store.ping()
        pricebook.get("HV-REP", "CENTRAL")  # triggers a reload check
        body = {"database": db_ok, "pricebook": pricebook.loaded, "legacy_circuit": legacy.breaker.state}
        return JSONResponse(body, status_code=200 if db_ok and pricebook.loaded else 503)

    @app.get("/metrics")
    async def metrics():
        return PlainTextResponse(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    # ---------- reference data ----------

    @app.get("/v1/services", dependencies=[v1])
    async def list_services():
        return {"services": [{"code": s.code, "label": s.label} for s in SERVICES.values()]}

    @app.get("/v1/service-area/{zip5}", dependencies=[v1])
    async def service_area(zip5: str):
        try:
            br = await legacy.branch_for_zip(zip5)
        except LegacyError as exc:
            if exc.code == "ERR-40":
                return {"zip": zip5, "served": False}
            raise
        return {"zip": zip5, "served": True, "branch": br["BR_NM"].title(), "region": br["REGION"]}

    @app.get("/v1/quote", dependencies=[v1])
    async def quote(service: str, zip: Annotated[str, Query(pattern=r"^\d{5}$")]):
        svc = SERVICES.get(service)
        if not svc:
            raise ApiError(422, "unknown_service", f"Unknown service {service!r}.")
        br = await legacy.branch_for_zip(zip)
        price = pricebook.get(svc.sku, br["REGION"])
        if not price:
            raise ApiError(503, "price_unavailable", "No current price. Tell the caller the technician will quote on site.")
        return {
            "service": svc.code,
            "diagnostic_fee_usd": price.diagnostic_fee_cents / 100,
            "typical_range_usd": [price.low_estimate_cents / 100, price.high_estimate_cents / 100],
            "price_effective": price.effective.isoformat(),
            "disclosure": "Estimate only. The technician confirms the final price before any work starts.",
        }

    # ---------- customers ----------

    @app.get("/v1/customers/lookup", dependencies=[v1])
    async def customer_lookup(phone: str):
        try:
            phone10 = normalize_phone(phone)
        except ValueError as exc:
            raise ApiError(422, "bad_phone", str(exc))
        recs = await legacy.find_customers_by_phone(phone10)
        return {
            "found": bool(recs),
            "customers": [
                {"customer_id": r["CUST_ID"], "name": from_legacy_name(r["CNAME"]), "zip": r["ZIP"],
                 "address_on_file": bool(r.get("ADDR1"))}
                for r in recs
            ],
        }

    # ---------- availability ----------

    @app.get("/v1/availability", dependencies=[v1])
    async def availability(
        service: str,
        zip: Annotated[str, Query(pattern=r"^\d{5}$")],
        start: date | None = None,
        days: Annotated[int, Query(ge=1)] = 3,
        limit: Annotated[int, Query(ge=1, le=20)] = 6,
    ):
        svc = SERVICES.get(service)
        if not svc:
            raise ApiError(422, "unknown_service", f"Unknown service {service!r}.")
        days = min(days, settings.availability_max_days)
        br = await legacy.branch_for_zip(zip)
        first = start or date.today() + timedelta(days=1)
        sem = asyncio.Semaphore(3)

        async def one_day(d: date):
            async with sem:
                return d, await legacy.slots(br["BR_CD"], d.strftime("%Y%m%d"), svc.skill)

        results = await asyncio.gather(*(one_day(first + timedelta(days=i)) for i in range(days)))
        offered, seen = [], set()
        for d, slots in sorted(results, key=lambda x: x[0]):
            for s in sorted(slots, key=lambda s: s["WIN"]):
                if (d, s["WIN"]) in seen:
                    continue  # one offer per window is enough for a caller
                seen.add((d, s["WIN"]))
                slot = Slot(br["BR_CD"], s["TECH_ID"], d, s["WIN"], svc.skill)
                offered.append({
                    "slot_id": slot.encode(settings.slot_signing_key),
                    "date": d.isoformat(),
                    "weekday": d.strftime("%A"),
                    "window": WINDOW_LABELS[s["WIN"]],
                })
        return {"branch": br["BR_NM"].title(), "slots": offered[:limit], "more_available": len(offered) > limit}

    # ---------- bookings ----------

    async def ensure_customer(c) -> str:
        existing = await legacy.find_customers_by_phone(c.phone)
        match = next((r for r in existing if r["ZIP"] == c.zip), existing[0] if len(existing) == 1 else None)
        if match:
            return match["CUST_ID"]
        return await legacy.add_customer(
            name=to_legacy_name(c.name), phone10=c.phone, address=c.address,
            city=c.city, state=c.state, zip5=c.zip,
        )

    @app.post("/v1/bookings", dependencies=[v1], status_code=201)
    async def create_booking(body: BookingIn, idempotency_key: Annotated[str, Header(min_length=8, max_length=128)]):
        claim = await store.claim(idempotency_key, request_fingerprint(body.model_dump()))
        if claim.kind == "replay":
            return JSONResponse(claim.record.response, status_code=claim.record.status_code,
                                headers={"Idempotent-Replay": "true"})
        if claim.kind == "mismatch":
            raise ApiError(422, "idempotency_key_reused", "This Idempotency-Key was used with a different request.")
        if claim.kind == "in_flight":
            raise ApiError(409, "request_in_progress", "The same booking is already being processed. Retry shortly.")

        try:
            try:
                slot = Slot.decode(body.slot_id, settings.slot_signing_key)
            except SlotTokenError as exc:
                raise ApiError(422, "invalid_slot", f"{exc}. Fetch availability again and offer a real slot.")
            svc = SERVICES[body.service]
            if slot.skill != svc.skill:
                raise ApiError(422, "slot_service_mismatch", "That slot belongs to a different trade.")
            if slot.day <= date.today():
                raise ApiError(422, "slot_expired", "That slot is no longer bookable. Fetch availability again.")

            customer_id = await ensure_customer(body.customer)
            job_no = await legacy.book_job(
                ext_ref=external_ref(idempotency_key), customer_id=customer_id, branch=slot.branch,
                tech_id=slot.tech_id, yyyymmdd=f"{slot.day:%Y%m%d}", window=slot.window, skill=slot.skill,
                problem=body.problem_summary, priority=PRIORITY_CODES[body.priority],
            )
        except Exception as exc:
            # Release the key so the client can retry. A retry is safe even if a write did land:
            # the key maps to the same EXT_REF, which book_job checks before posting again.
            await store.release(idempotency_key)
            outcome = getattr(exc, "error", None) or getattr(exc, "code", None) or "dispatch_unavailable"
            await store.audit(body.call_id, "booking.create", str(outcome), service=body.service)
            raise

        response = {
            "booking_id": job_no,
            "service": svc.label,
            "date": slot.day.isoformat(),
            "weekday": slot.day.strftime("%A"),
            "window": WINDOW_LABELS[slot.window],
            "customer_id": customer_id,
            "confirmation_read_back": (
                f"You're booked for {svc.label.lower()} on {slot.day:%A, %B} {slot.day.day}, "
                f"between {WINDOW_LABELS[slot.window]}. Your booking number is {job_no}."
            ),
        }
        await store.complete(idempotency_key, 201, response)
        await store.audit(body.call_id, "booking.create", "ok", booking_id=job_no, service=body.service,
                          customer_id=customer_id)
        return response

    @app.get("/v1/bookings", dependencies=[v1])
    async def bookings_for_phone(phone: str):
        try:
            phone10 = normalize_phone(phone)
        except ValueError as exc:
            raise ApiError(422, "bad_phone", str(exc))
        out = []
        for cust in await legacy.find_customers_by_phone(phone10):
            for j in await legacy.open_jobs_for_customer(cust["CUST_ID"]):
                if j["DT"] < f"{date.today():%Y%m%d}":
                    continue
                d = date(int(j["DT"][:4]), int(j["DT"][4:6]), int(j["DT"][6:]))
                out.append({"booking_id": j["JOB_NO"], "date": d.isoformat(), "weekday": d.strftime("%A"),
                            "window": WINDOW_LABELS.get(j["WIN"], j["WIN"])})
        return {"bookings": out}

    @app.post("/v1/bookings/{booking_id}/cancel", dependencies=[v1])
    async def cancel_booking(booking_id: str, phone: str, call_id: str, reason: str = "caller cancelled"):
        try:
            phone10 = normalize_phone(phone)
        except ValueError as exc:
            raise ApiError(422, "bad_phone", str(exc))
        job = await legacy.get_job(booking_id)
        owners = {c["CUST_ID"] for c in await legacy.find_customers_by_phone(phone10)}
        if not job or job["CUST_ID"] not in owners:
            # Same answer for "doesn't exist" and "not yours": don't leak other customers' bookings.
            await store.audit(call_id, "booking.cancel", "not_found_or_not_owner", booking_id=booking_id)
            raise ApiError(404, "not_found", "No booking with that number for this phone number.")
        await legacy.cancel_job(booking_id, reason)
        await store.audit(call_id, "booking.cancel", "ok", booking_id=booking_id)
        return {"booking_id": booking_id, "cancelled": True}

    # ---------- safety + degraded mode ----------

    @app.post("/v1/escalations", dependencies=[v1])
    async def escalate(body: EscalationIn):
        br = await legacy.branch_for_zip(body.zip)
        oncall = await legacy.on_call(br["BR_CD"])
        await store.audit(body.call_id, "escalation", "transfer", branch=br["BR_CD"], reason=body.reason)
        return {"action": "transfer", "transfer_to": "+1" + oncall["ONCALL_PHN"], "branch": br["BR_NM"].title()}

    @app.post("/v1/callbacks", dependencies=[v1], status_code=201)
    async def request_callback(body: CallbackIn):
        cb = await store.add_callback(call_id=body.call_id, phone=body.phone, name=body.name,
                                      zip=body.zip, reason=body.reason)
        await store.audit(body.call_id, "callback.create", "ok", callback_id=cb.id)
        return {"callback_id": cb.id, "status": "queued"}

    @app.get("/v1/callbacks", dependencies=[v1])
    async def list_callbacks():
        return {"callbacks": [
            {"callback_id": c.id, "created": c.ts.isoformat(), "call_id": c.call_id, "phone": c.phone,
             "name": c.name, "zip": c.zip, "reason": c.reason}
            for c in await store.open_callbacks()
        ]}

    @app.get("/v1/calls/{call_id}/audit", dependencies=[v1])
    async def call_audit(call_id: str):
        return {"call_id": call_id, "events": [
            {"ts": e.ts.isoformat(), "action": e.action, "outcome": e.outcome, "detail": e.detail}
            for e in await store.audit_for_call(call_id)
        ]}

    # ---------- call records + ops ----------

    @app.post("/v1/calls/{call_id}/end", dependencies=[v1], status_code=201)
    async def call_end(call_id: str, body: CallEnd):
        await store.audit(call_id, "call.end", body.outcome, duration_s=body.duration_s, tools=body.tools)
        return {"recorded": True}

    @app.get("/v1/ops/summary", dependencies=[ops])
    async def ops_summary(hours: Annotated[int, Query(ge=1, le=168)] = 24):
        return await summary(store, hours=hours, breaker_state=legacy.breaker.state,
                             avg_ticket_usd=settings.avg_ticket_usd)

    @app.post("/v1/callbacks/{callback_id}/done", dependencies=[ops])
    async def callback_done(callback_id: int):
        if not await store.close_callback(callback_id):
            raise ApiError(404, "not_found", "No open callback with that id.")
        await store.audit(f"callback-{callback_id}", "callback.done", "ok")
        return {"callback_id": callback_id, "status": "done"}

    @app.get("/ops", response_class=HTMLResponse, include_in_schema=False)
    async def ops_dashboard():
        return DASHBOARD_HTML

    return app
