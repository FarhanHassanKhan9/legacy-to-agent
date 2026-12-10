"""PII redaction for logs and the audit trail. Calls carry names, phones and home addresses."""

from __future__ import annotations

import logging
import re
from typing import Any

_PHONE = re.compile(r"(?<!\d)(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{2}(\d{2})(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_STREET = re.compile(r"\b\d{2,6}\s+(?:[A-Za-z0-9]+\s){0,4}?"
                     r"(?:st|street|dr|drive|ln|lane|rd|road|ave|avenue|blvd|ct|court|trl|trail|way|bend|meadow)\b",
                     re.IGNORECASE)

PII_FIELDS = {"name", "address", "customer_name", "cname", "addr1"}


def redact_text(text: str) -> str:
    text = _EMAIL.sub("[email]", text)
    text = _STREET.sub("[address]", text)
    return _PHONE.sub(lambda m: f"[phone ..{m.group(1)}]", text)


def redact(value: Any) -> Any:
    """Redact a JSON-like structure. Known PII keys are masked whole; other strings are scanned."""
    if isinstance(value, dict):
        return {k: ("[redacted]" if k.lower() in PII_FIELDS else redact(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


class RedactingFilter(logging.Filter):
    """Redacts log messages and their arguments.

    Arguments are redacted one by one (not merged into the message) because some
    formatters, like uvicorn's access log, unpack them positionally. Numbers pass
    through untouched; strings and objects such as URLs are redacted as text.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_text(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(
                a if isinstance(a, (int, float)) or a is None else redact_text(str(a)) for a in record.args
            )
        elif isinstance(record.args, dict):
            record.args = redact(record.args)
        return True
