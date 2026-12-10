"""Domain language the voice agent speaks, and the translations to and from legacy codes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
from dataclasses import dataclass
from datetime import date, datetime

from pydantic import BaseModel, Field, field_validator


@dataclass(frozen=True)
class Service:
    code: str
    label: str
    skill: str  # legacy trade code
    sku: str    # price book SKU


SERVICES: dict[str, Service] = {
    s.code: s
    for s in [
        Service("ac_repair", "AC repair", "HVAC", "HV-REP"),
        Service("heating_repair", "Heating repair", "HVAC", "HV-HEAT"),
        Service("hvac_maintenance", "HVAC tune-up", "HVAC", "HV-TUNE"),
        Service("plumbing_repair", "Plumbing repair", "PLMB", "PL-REP"),
        Service("drain_cleaning", "Drain cleaning", "PLMB", "PL-DRN"),
        Service("water_heater", "Water heater service", "PLMB", "PL-WH"),
        Service("electrical_repair", "Electrical repair", "ELEC", "EL-REP"),
    ]
}

WINDOW_LABELS = {"W1": "8am to 12pm", "W2": "12pm to 4pm", "W3": "4pm to 8pm"}
PRIORITY_CODES = {"routine": 3, "urgent": 2}


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw)
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    if len(digits) != 10:
        raise ValueError("phone must be a 10-digit US number")
    return digits


def to_legacy_name(full_name: str) -> str:
    parts = full_name.strip().split()
    if len(parts) < 2:
        return full_name.strip().upper()[:30]
    return f"{parts[-1]}, {' '.join(parts[:-1])}".upper()[:30]


def from_legacy_name(cname: str) -> str:
    last, _, first = cname.partition(",")
    return f"{first.strip().title()} {last.strip().title()}".strip()


def external_ref(idempotency_key: str) -> str:
    """Legacy EXT_REF holds 40 chars; hash the key so any client key length works."""
    return "IK" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:32]


# ---------- signed slot tokens ----------

class SlotTokenError(ValueError):
    pass


@dataclass(frozen=True)
class Slot:
    branch: str
    tech_id: str
    day: date
    window: str
    skill: str

    def encode(self, key: str) -> str:
        body = f"{self.branch}|{self.tech_id}|{self.day:%Y%m%d}|{self.window}|{self.skill}"
        sig = hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()[:16]
        return base64.urlsafe_b64encode(f"{body}|{sig}".encode()).decode().rstrip("=")

    @classmethod
    def decode(cls, token: str, key: str) -> "Slot":
        try:
            raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)).decode()
            branch, tech, day, window, skill, sig = raw.split("|")
        except Exception as exc:
            raise SlotTokenError("malformed slot_id") from exc
        body = f"{branch}|{tech}|{day}|{window}|{skill}"
        expected = hmac.new(key.encode(), body.encode(), hashlib.sha256).hexdigest()[:16]
        if not hmac.compare_digest(sig, expected):
            raise SlotTokenError("slot_id was not issued by this gateway")
        return cls(branch, tech, datetime.strptime(day, "%Y%m%d").date(), window, skill)


# ---------- API models ----------

class CustomerIn(BaseModel):
    phone: str
    name: str = Field(min_length=2, max_length=60)
    address: str = Field(min_length=3, max_length=80)
    city: str = Field(default="", max_length=40)
    state: str = Field(default="TX", min_length=2, max_length=2)
    zip: str = Field(pattern=r"^\d{5}$")

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_phone(v)


class BookingIn(BaseModel):
    call_id: str = Field(min_length=1, max_length=64)
    slot_id: str
    service: str
    problem_summary: str = Field(min_length=3, max_length=500)
    priority: str = Field(default="routine", pattern="^(routine|urgent)$")
    customer: CustomerIn

    @field_validator("service")
    @classmethod
    def _service(cls, v: str) -> str:
        if v not in SERVICES:
            raise ValueError(f"unknown service; expected one of {sorted(SERVICES)}")
        return v


class EscalationIn(BaseModel):
    call_id: str
    zip: str = Field(pattern=r"^\d{5}$")
    phone: str
    reason: str = Field(min_length=3, max_length=300)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_phone(v)


class CallbackIn(BaseModel):
    call_id: str
    phone: str
    name: str | None = None
    zip: str | None = Field(default=None, pattern=r"^\d{5}$")
    reason: str = Field(min_length=3, max_length=300)

    @field_validator("phone")
    @classmethod
    def _phone(cls, v: str) -> str:
        return normalize_phone(v)
