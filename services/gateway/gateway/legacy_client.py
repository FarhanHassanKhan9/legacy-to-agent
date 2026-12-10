"""Anti-corruption layer for NV-DISPATCH.

Everything that knows about the legacy system's XML, error codes and quirks lives
in this file. Nothing outside it should ever see a field called CNAME or BR_CD.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
from defusedxml import ElementTree as ET
from prometheus_client import Counter, Histogram

from .resilience import CircuitBreaker, CircuitOpenError, backoff_delay

log = logging.getLogger("gateway.legacy")

LEGACY_CALLS = Counter("legacy_calls_total", "Calls to the legacy dispatch system", ["op", "outcome"])
LEGACY_LATENCY = Histogram("legacy_call_seconds", "Legacy call latency", ["op"])
BOOKING_RECOVERIES = Counter(
    "booking_recoveries_total", "Bookings recovered by reference lookup after an ambiguous failure"
)


class LegacyUnavailable(Exception):
    """The legacy system did not give a usable answer. Safe to retry reads; writes need care."""


class LegacyError(Exception):
    """The legacy system answered with a business error (not found, slot taken, ...)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code} {message}")
        self.code = code
        self.message = message


# Legacy status codes that mean "try again later", not "your request is wrong".
TRANSIENT_CODES = {"ERR-99"}


def _records(root: Any, tag: str) -> list[dict[str, str]]:
    return [{child.tag: (child.text or "").strip() for child in el} for el in root.iter(tag)]


class LegacyDispatchClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout_s: float = 4.0,
        max_attempts: int = 3,
        backoff_base_s: float = 0.2,
        breaker: CircuitBreaker | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx.AsyncClient(
            base_url=base_url,
            headers={"X-DSP-KEY": api_key},
            timeout=timeout_s,
            transport=transport,
        )
        self.max_attempts = max_attempts
        self.backoff_base_s = backoff_base_s
        self.breaker = breaker or CircuitBreaker()

    async def aclose(self) -> None:
        await self._http.aclose()

    # ---------- transport ----------

    async def _once(self, op: str, method: str, path: str, **kwargs: Any) -> Any:
        """One attempt. Returns the parsed XML root, or raises LegacyUnavailable / LegacyError."""
        self.breaker.before_call()
        started = time.perf_counter()
        try:
            resp = await self._http.request(method, path, **kwargs)
        except httpx.HTTPError as exc:
            self.breaker.record_failure()
            LEGACY_CALLS.labels(op, "transport_error").inc()
            raise LegacyUnavailable(f"{op}: {type(exc).__name__}") from exc
        finally:
            LEGACY_LATENCY.labels(op).observe(time.perf_counter() - started)

        if resp.status_code >= 500:
            self.breaker.record_failure()
            LEGACY_CALLS.labels(op, f"http_{resp.status_code}").inc()
            raise LegacyUnavailable(f"{op}: HTTP {resp.status_code}")

        try:
            root = ET.fromstring(resp.content)
            status = (root.findtext("STATUS") or "").strip()
        except ET.ParseError as exc:
            self.breaker.record_failure()
            LEGACY_CALLS.labels(op, "bad_xml").inc()
            raise LegacyUnavailable(f"{op}: unparseable response") from exc

        if status == "OK":
            self.breaker.record_success()
            LEGACY_CALLS.labels(op, "ok").inc()
            return root

        code, _, message = status.partition(" ")
        if code in TRANSIENT_CODES:
            self.breaker.record_failure()
            LEGACY_CALLS.labels(op, "transient_error").inc()
            raise LegacyUnavailable(f"{op}: {status}")
        # A business error still proves the system is up.
        self.breaker.record_success()
        LEGACY_CALLS.labels(op, code).inc()
        raise LegacyError(code, message)

    async def _read(self, op: str, path: str, params: dict[str, str]) -> Any:
        """Reads are idempotent, so they are retried with backoff."""
        last: Exception | None = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                return await self._once(op, "GET", path, params=params)
            except LegacyUnavailable as exc:
                last = exc
                if attempt < self.max_attempts:
                    await asyncio.sleep(backoff_delay(attempt, self.backoff_base_s))
            except CircuitOpenError as exc:
                raise LegacyUnavailable(str(exc)) from exc
        raise last  # type: ignore[misc]

    # ---------- reads ----------

    async def find_customers_by_phone(self, phone10: str) -> list[dict[str, str]]:
        try:
            root = await self._read("get_customer", "/DSP/GetCustByPhone", {"PHN": phone10})
        except LegacyError as exc:
            if exc.code == "ERR-20":
                return []
            raise
        return _records(root, "CUSTREC")

    async def branch_for_zip(self, zip5: str) -> dict[str, str]:
        root = await self._read("get_branch", "/DSP/GetBranchByZip", {"ZIP": zip5})
        return _records(root, "BRREC")[0]

    async def slots(self, branch: str, yyyymmdd: str, skill: str) -> list[dict[str, str]]:
        root = await self._read("get_slots", "/DSP/GetSlots", {"BR_CD": branch, "DT": yyyymmdd, "SKILL": skill})
        return _records(root, "SLOT")

    async def jobs_by_ref(self, ext_ref: str) -> list[dict[str, str]]:
        try:
            root = await self._read("get_job_by_ref", "/DSP/GetJobByRef", {"EXT_REF": ext_ref})
        except LegacyError as exc:
            if exc.code == "ERR-20":
                return []
            raise
        return _records(root, "JOBREC")

    async def open_jobs_for_customer(self, customer_id: str) -> list[dict[str, str]]:
        try:
            root = await self._read("get_jobs_by_cust", "/DSP/GetJobsByCust", {"CUST_ID": customer_id})
        except LegacyError as exc:
            if exc.code == "ERR-20":
                return []
            raise
        return _records(root, "JOBREC")

    async def get_job(self, job_no: str) -> dict[str, str] | None:
        try:
            root = await self._read("get_job", "/DSP/GetJob", {"JOB_NO": job_no})
        except LegacyError as exc:
            if exc.code == "ERR-20":
                return None
            raise
        return _records(root, "JOBREC")[0]

    async def on_call(self, branch: str) -> dict[str, str]:
        root = await self._read("on_call", "/DSP/OnCall", {"BR_CD": branch})
        return _records(root, "ONCALL")[0]

    # ---------- writes (non-idempotent upstream, made safe here) ----------

    async def add_customer(self, *, name: str, phone10: str, address: str, city: str, state: str, zip5: str) -> str:
        """AddCust has no dedupe. After an ambiguous failure, look the phone up before trying again."""
        form = {"CNAME": name, "PHN": phone10, "ADDR1": address, "CITY": city, "ST": state, "ZIP": zip5}
        for attempt in range(1, self.max_attempts + 1):
            try:
                root = await self._once("add_customer", "POST", "/DSP/AddCust", data=form)
                return root.findtext("CUST_ID")
            except CircuitOpenError as exc:
                raise LegacyUnavailable(str(exc)) from exc
            except LegacyUnavailable:
                existing = await self._safe_lookup(self.find_customers_by_phone, phone10)
                if existing:
                    return existing[-1]["CUST_ID"]
                if attempt == self.max_attempts:
                    raise
                await asyncio.sleep(backoff_delay(attempt, self.backoff_base_s))
        raise AssertionError("unreachable")

    async def book_job(
        self, *, ext_ref: str, customer_id: str, branch: str, tech_id: str, yyyymmdd: str, window: str,
        skill: str, problem: str, priority: int,
    ) -> str:
        """Book exactly once.

        BookJob can commit and still fail to answer ("ghost commit"). We send our
        idempotency key as EXT_REF, and after any ambiguous failure we ask the legacy
        system whether a job with that reference already exists before we retry.
        """
        form = {
            "CUST_ID": customer_id, "BR_CD": branch, "TECH_ID": tech_id, "DT": yyyymmdd, "WIN": window,
            "SKILL": skill, "PROB_DESC": problem, "PRI": str(priority), "EXT_REF": ext_ref,
        }
        # A retried request (same key) may already have landed on an earlier call.
        prior = await self.jobs_by_ref(ext_ref)
        if prior:
            BOOKING_RECOVERIES.inc()
            return prior[0]["JOB_NO"]
        for attempt in range(1, self.max_attempts + 1):
            try:
                root = await self._once("book_job", "POST", "/DSP/BookJob", data=form)
                return root.findtext("JOB_NO")
            except CircuitOpenError as exc:
                raise LegacyUnavailable(str(exc)) from exc
            except LegacyError as exc:
                if exc.code == "ERR-31":
                    # Our own earlier attempt may hold the slot. Check before reporting a clash.
                    mine = await self._safe_lookup(self.jobs_by_ref, ext_ref)
                    if mine:
                        BOOKING_RECOVERIES.inc()
                        return mine[0]["JOB_NO"]
                raise
            except LegacyUnavailable:
                mine = await self._safe_lookup(self.jobs_by_ref, ext_ref)
                if mine:
                    BOOKING_RECOVERIES.inc()
                    log.warning("booking recovered after ambiguous failure", extra={"ext_ref": ext_ref})
                    return mine[0]["JOB_NO"]
                if attempt == self.max_attempts:
                    raise
                await asyncio.sleep(backoff_delay(attempt, self.backoff_base_s))
        raise AssertionError("unreachable")

    async def cancel_job(self, job_no: str, reason: str) -> None:
        for attempt in range(1, self.max_attempts + 1):
            try:
                await self._once("cancel_job", "POST", "/DSP/CxlJob", data={"JOB_NO": job_no, "RSN": reason})
                return
            except CircuitOpenError as exc:
                raise LegacyUnavailable(str(exc)) from exc
            except LegacyError as exc:
                if exc.code == "ERR-33":
                    return  # already cancelled, possibly by our own earlier attempt
                raise
            except LegacyUnavailable:
                if attempt == self.max_attempts:
                    raise
                await asyncio.sleep(backoff_delay(attempt, self.backoff_base_s))

    @staticmethod
    async def _safe_lookup(fn, *args):
        try:
            return await fn(*args)
        except (LegacyUnavailable, LegacyError):
            return None
