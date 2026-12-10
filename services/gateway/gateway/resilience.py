"""Small, dependency-free resilience primitives: a circuit breaker and jittered backoff.

Kept in-house on purpose: the behaviour is easy to read in a review and easy to test.
"""

from __future__ import annotations

import random
import time
from dataclasses import dataclass, field


class CircuitOpenError(Exception):
    """Raised instead of calling the legacy system while the breaker is open."""


@dataclass
class CircuitBreaker:
    failure_threshold: int = 5
    reset_after_s: float = 20.0
    clock: callable = time.monotonic
    _failures: int = field(default=0, init=False)
    _opened_at: float | None = field(default=None, init=False)

    @property
    def state(self) -> str:
        if self._opened_at is None:
            return "closed"
        if self.clock() - self._opened_at >= self.reset_after_s:
            return "half_open"
        return "open"

    def before_call(self) -> None:
        if self.state == "open":
            raise CircuitOpenError("legacy dispatch circuit is open")

    def record_success(self) -> None:
        self._failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        if self.state == "half_open":
            # The single trial call failed: stay open for another full period.
            self._opened_at = self.clock()
            return
        self._failures += 1
        if self._failures >= self.failure_threshold:
            self._opened_at = self.clock()


def backoff_delay(attempt: int, base_s: float, cap_s: float = 2.0, rng: random.Random | None = None) -> float:
    """Full-jitter exponential backoff (attempt starts at 1)."""
    rng = rng or random
    return rng.uniform(0, min(cap_s, base_s * 2 ** (attempt - 1)))
