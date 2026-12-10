"""Gateway-owned state: idempotency records, the audit trail and the callback queue.

SQLite for local runs and tests, Postgres in docker compose: same code, set DATABASE_URL.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from .redact import redact


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"
    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    status_code: Mapped[int | None] = mapped_column(Integer, nullable=True)  # None = in flight
    response: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    call_id: Mapped[str] = mapped_column(String(64), index=True)
    action: Mapped[str] = mapped_column(String(40))
    outcome: Mapped[str] = mapped_column(String(40))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class CallbackRequest(Base):
    __tablename__ = "callback_requests"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    call_id: Mapped[str] = mapped_column(String(64))
    phone: Mapped[str] = mapped_column(String(10))
    name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    zip: Mapped[str | None] = mapped_column(String(5), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def request_fingerprint(body: Any) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


class Claim:
    """Result of trying to claim an idempotency key."""

    def __init__(self, kind: str, record: IdempotencyRecord | None = None) -> None:
        self.kind = kind  # "new" | "replay" | "mismatch" | "in_flight"
        self.record = record


class Store:
    def __init__(self, database_url: str) -> None:
        self.engine: AsyncEngine = create_async_engine(database_url)
        self.session = async_sessionmaker(self.engine, expire_on_commit=False)

    async def init(self) -> None:
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def ping(self) -> bool:
        try:
            async with self.engine.connect() as conn:
                await conn.exec_driver_sql("SELECT 1")
            return True
        except Exception:
            return False

    async def close(self) -> None:
        await self.engine.dispose()

    # ---------- idempotency ----------

    async def claim(self, key: str, fingerprint: str) -> Claim:
        async with self.session() as s:
            s.add(IdempotencyRecord(key=key, request_hash=fingerprint))
            try:
                await s.commit()
                return Claim("new")
            except IntegrityError:
                await s.rollback()
            existing = await s.get(IdempotencyRecord, key)
        if existing is None:  # released between our insert and read: try once more
            return await self.claim(key, fingerprint)
        if existing.request_hash != fingerprint:
            return Claim("mismatch", existing)
        if existing.status_code is None:
            return Claim("in_flight", existing)
        return Claim("replay", existing)

    async def complete(self, key: str, status_code: int, response: dict) -> None:
        async with self.session() as s:
            rec = await s.get(IdempotencyRecord, key)
            rec.status_code, rec.response = status_code, response
            await s.commit()

    async def release(self, key: str) -> None:
        """Forget a claim whose outcome is known not to have changed anything, so the client may retry."""
        async with self.session() as s:
            await s.execute(delete(IdempotencyRecord).where(IdempotencyRecord.key == key))
            await s.commit()

    # ---------- audit + callbacks ----------

    async def audit(self, call_id: str, action: str, outcome: str, **detail: Any) -> None:
        async with self.session() as s:
            s.add(AuditEvent(call_id=call_id, action=action, outcome=outcome, detail=redact(detail)))
            await s.commit()

    async def audit_for_call(self, call_id: str) -> list[AuditEvent]:
        async with self.session() as s:
            rows = await s.execute(select(AuditEvent).where(AuditEvent.call_id == call_id).order_by(AuditEvent.id))
            return list(rows.scalars())

    async def add_callback(self, **fields: Any) -> CallbackRequest:
        async with self.session() as s:
            cb = CallbackRequest(**fields)
            s.add(cb)
            await s.commit()
            return cb

    async def open_callbacks(self, limit: int = 100) -> list[CallbackRequest]:
        async with self.session() as s:
            rows = await s.execute(
                select(CallbackRequest).where(CallbackRequest.status == "open").order_by(CallbackRequest.ts).limit(limit)
            )
            return list(rows.scalars())

    async def events_since(self, since: datetime, max_rows: int = 50_000) -> list[AuditEvent]:
        # Filtered in Python: SQLite and Postgres disagree on comparing timezone-aware timestamps,
        # and a week of events for one client is small. Move this into SQL with an index at scale.
        async with self.session() as s:
            rows = await s.execute(select(AuditEvent).order_by(AuditEvent.id.desc()).limit(max_rows))
            events = [e for e in rows.scalars() if _aware(e.ts) >= since]
        return list(reversed(events))

    async def close_callback(self, callback_id: int) -> bool:
        async with self.session() as s:
            cb = await s.get(CallbackRequest, callback_id)
            if cb is None or cb.status != "open":
                return False
            cb.status = "done"
            await s.commit()
            return True
