from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from application.resilience import CircuitBreakers


def test_circuit_breaker_opens_after_threshold_and_recovers_with_probe():
    now = [100.0]
    breaker = CircuitBreakers(threshold=2, reset_seconds=5.0, clock=lambda: now[0])

    def fail():
        raise RuntimeError("upstream unavailable")

    for _ in range(2):
        with pytest.raises(RuntimeError):
            breaker.execute("pms", fail)
    assert breaker.snapshot()["pms"]["state"] == "OPEN"
    with pytest.raises(HTTPException) as blocked:
        breaker.execute("pms", lambda: SimpleNamespace(status_code=200))
    assert blocked.value.status_code == 503

    now[0] += 5.1
    assert breaker.execute("pms", lambda: SimpleNamespace(status_code=200)).status_code == 200
    assert breaker.snapshot()["pms"]["state"] == "CLOSED"
    assert breaker.snapshot()["pms"]["failures"] == 0


def test_circuit_breaker_counts_server_errors_and_does_not_retry_mutations():
    breaker = CircuitBreakers(threshold=1, reset_seconds=10)
    calls = []
    response = SimpleNamespace(status_code=503)
    assert breaker.execute("network", lambda: (calls.append("once"), response)[1]) is response
    assert calls == ["once"]
    assert breaker.snapshot()["network"]["state"] == "OPEN"


def test_business_4xx_does_not_open_or_increment_circuit():
    breaker = CircuitBreakers(threshold=2, reset_seconds=10)
    for status in (400, 401, 403, 404, 409, 422):
        with pytest.raises(HTTPException):
            breaker.execute("pms", lambda status=status: (_ for _ in ()).throw(HTTPException(status, "business error")))
    assert breaker.snapshot()["pms"]["state"] == "CLOSED"
    assert breaker.snapshot()["pms"]["failures"] == 0


def test_rate_limit_and_timeout_http_errors_count_as_transient_failures():
    breaker = CircuitBreakers(threshold=2, reset_seconds=10)
    for status in (429, 408):
        with pytest.raises(HTTPException):
            breaker.execute("network", lambda status=status: (_ for _ in ()).throw(HTTPException(status, "retry later")))
    assert breaker.snapshot()["network"]["state"] == "OPEN"
