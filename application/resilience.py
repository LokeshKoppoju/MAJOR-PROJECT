"""Per-upstream circuit breakers. Mutating calls are never retried automatically."""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from fastapi import HTTPException


@dataclass
class _State:
    failures: int = 0
    opened_until: float = 0.0
    probe_active: bool = False


class CircuitBreakers:
    def __init__(self, *, threshold: int = 5, reset_seconds: float = 15.0, clock=time.monotonic):
        self.threshold = threshold
        self.reset_seconds = reset_seconds
        self.clock = clock
        self._lock = threading.RLock()
        self._states: dict[str, _State] = {}

    def execute(self, name: str, operation):
        now = self.clock()
        with self._lock:
            state = self._states.setdefault(name, _State())
            if state.opened_until > now:
                raise HTTPException(503, f"{name} circuit is open; retry after the upstream recovery window")
            if state.opened_until and state.opened_until <= now:
                if state.probe_active:
                    raise HTTPException(503, f"{name} recovery probe is already in progress")
                state.probe_active = True
        try:
            result = operation()
            status = int(getattr(result, "status_code", 200))
            # A business/authentication 4xx proves the upstream responded; it is
            # not evidence of an unhealthy dependency. Treat overload and timeout
            # responses as transient infrastructure failures.
            if status >= 500 or status in {408, 425, 429}:
                self._failure(name)
            else:
                self._success(name)
            return result
        except HTTPException as exc:
            if exc.status_code >= 500 or exc.status_code in {408, 425, 429}:
                self._failure(name)
            else:
                self._success(name)
            raise
        except Exception:
            self._failure(name)
            raise

    def _failure(self, name):
        with self._lock:
            state = self._states.setdefault(name, _State())
            state.failures += 1
            state.probe_active = False
            if state.failures >= self.threshold:
                state.opened_until = self.clock() + self.reset_seconds

    def _success(self, name):
        with self._lock:
            self._states[name] = _State()

    def snapshot(self):
        now = self.clock()
        with self._lock:
            return {name: {"state": "OPEN" if s.opened_until > now else "HALF_OPEN" if s.opened_until else "CLOSED",
                           "failures": s.failures,
                           "retry_after_seconds": max(0, round(s.opened_until - now, 2))}
                    for name, s in self._states.items()}


breakers = CircuitBreakers()
