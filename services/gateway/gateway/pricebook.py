"""Reads the nightly price book CSV that NV-DISPATCH exports, and reloads it when the file changes."""

from __future__ import annotations

import csv
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime

log = logging.getLogger("gateway.pricebook")


@dataclass(frozen=True)
class Price:
    sku: str
    region: str
    diagnostic_fee_cents: int
    low_estimate_cents: int
    high_estimate_cents: int
    effective: date


def _cents(raw: str) -> int:
    cleaned = raw.strip().replace("$", "").replace(",", "")
    return round(float(cleaned or 0) * 100)


class PriceBook:
    def __init__(self, path: str) -> None:
        self.path = path
        self._mtime: float | None = None
        self._prices: dict[tuple[str, str], Price] = {}

    @property
    def loaded(self) -> bool:
        return bool(self._prices)

    def _maybe_reload(self) -> None:
        try:
            mtime = os.path.getmtime(self.path)
        except OSError:
            if not self._prices:
                log.error("price book missing", extra={"path": self.path})
            return  # keep serving the last good copy
        if mtime == self._mtime:
            return
        prices: dict[tuple[str, str], Price] = {}
        today = date.today()
        try:
            with open(self.path, newline="", encoding="latin-1") as fh:
                for row in csv.DictReader(fh):
                    row = {k.strip(): (v or "").strip() for k, v in row.items()}
                    eff = datetime.strptime(row["EFF_DT"], "%Y%m%d").date()
                    if eff > today:
                        continue  # future-dated price, not live yet
                    price = Price(row["SKU"], row["REGION"], _cents(row["DIAG_FEE"]),
                                  _cents(row["LOW_EST"]), _cents(row["HIGH_EST"]), eff)
                    key = (price.sku, price.region)
                    if key not in prices or prices[key].effective < eff:
                        prices[key] = price
        except (KeyError, ValueError) as exc:
            log.error("price book unreadable, keeping previous copy", extra={"error": str(exc)})
            return
        self._prices, self._mtime = prices, mtime
        log.info("price book loaded", extra={"rows": len(prices)})

    def get(self, sku: str, region: str) -> Price | None:
        self._maybe_reload()
        return self._prices.get((sku, region))
