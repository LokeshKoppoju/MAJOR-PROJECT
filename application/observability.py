"""Request correlation IDs shared across gateway, tools, and service adapters."""
from __future__ import annotations

import contextvars
import re
import uuid

_request_id = contextvars.ContextVar('parkflow_request_id', default=None)
_VALID = re.compile(r'^[A-Za-z0-9._-]{8,80}$')


def new_request_id(supplied: str | None = None) -> str:
    if isinstance(supplied, str) and _VALID.fullmatch(supplied):
        return supplied
    return uuid.uuid4().hex


def bind_request_id(value: str):
    return _request_id.set(value)


def reset_request_id(token):
    _request_id.reset(token)


def current_request_id():
    return _request_id.get()
