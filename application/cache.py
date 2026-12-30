"""Best-effort Redis cache for non-sensitive, non-authoritative read models.

The application remains correct when Redis is absent or unavailable. Never put
availability, booking, payment, credential, or other security-sensitive state here.
"""
from __future__ import annotations

import json
import logging
import math
import os
import threading
import time

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_client = None
_initialized = False
_retry_after = 0.0


def _retry_delay():
    try:
        configured = float(os.getenv("PARKFLOW_CACHE_RETRY_SECONDS", "5"))
    except (TypeError, ValueError):
        configured = 5.0
    if not math.isfinite(configured):
        configured = 5.0
    return max(1.0, min(60.0, configured))


def _redis_client():
    global _client, _initialized, _retry_after
    with _lock:
        if _client is not None:
            return _client
        now = time.monotonic()
        if _initialized and now < _retry_after:
            return None
        url = os.getenv("PARKFLOW_CACHE_REDIS_URL") or os.getenv("AGENT_REDIS_URL")
        if not url:
            _initialized = True
            _retry_after = float("inf")  # no configured cache; no repeated import/probe
            return None
        try:
            import redis
            client = redis.Redis.from_url(
                url, decode_responses=True, socket_connect_timeout=0.25,
                socket_timeout=0.25, retry_on_timeout=False,
            )
            client.ping()
            _client, _initialized, _retry_after = client, True, 0.0
        except Exception as exc:
            logger.info("Redis cache unavailable (%s); continuing without cache", type(exc).__name__)
            _client, _initialized = None, True
            _retry_after = now + _retry_delay()
        return _client


def _disable_client(exc):
    global _client, _initialized, _retry_after
    with _lock:
        _client = None
        _initialized = True
        _retry_after = time.monotonic() + _retry_delay()
    logger.info("Redis cache operation bypassed (%s); reconnect will be retried", type(exc).__name__)


def get_json(key: str):
    client = _redis_client()
    if client is None:
        return None
    try:
        raw = client.get(key)
        return json.loads(raw) if raw is not None else None
    except Exception as exc:
        _disable_client(exc)
        return None


def set_json(key: str, value, ttl_seconds: int = 30) -> bool:
    client = _redis_client()
    if client is None:
        return False
    try:
        client.setex(key, max(1, int(ttl_seconds)), json.dumps(value, separators=(",", ":")))
        return True
    except Exception as exc:
        _disable_client(exc)
        return False


def delete(key: str) -> None:
    client = _redis_client()
    if client is None:
        return
    try:
        client.delete(key)
    except Exception as exc:
        _disable_client(exc)


def reset_for_tests(client=None) -> None:
    """Test hook; not exposed through the application API."""
    global _client, _initialized, _retry_after
    with _lock:
        _client, _initialized, _retry_after = client, client is not None, 0.0
