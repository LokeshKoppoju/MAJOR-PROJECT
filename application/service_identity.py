"""Short-lived gateway-to-PMS identity, signed with a key unique to each facility.

The gateway holds the master secret. Each PMS receives only its own derived key,
so one facility's PMS cannot mint tokens that another facility accepts.
"""
import base64
import hashlib
import hmac
import json
import os
import time
import secrets
from urllib.parse import urlencode

ISSUER = "parkflow-gateway"
LIFETIME_SECONDS = 60


def master():
    value = os.getenv("PARKFLOW_SERVICE_SECRET", "")
    return value if len(value) >= 32 else None


def facility_key(secret, parking_id):
    return hmac.new(secret.encode(), ("pms-service:" + parking_id).encode(), hashlib.sha256).hexdigest()


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def body_bytes(payload):
    """Canonical JSON body sent byte-for-byte with a scoped service token."""
    if payload is None:
        return b""
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def canonical_path(path, params=None):
    query = urlencode(params, doseq=True) if params else ""
    return path + ("?" + query if query else "")


def request_scope_hash(method, path, params=None, body=b""):
    """Bind a one-use service identity to one HTTP method, target and body."""
    if not isinstance(body, bytes):
        raise TypeError("service request body must be bytes")
    canonical = "\n".join((str(method).upper(), canonical_path(path, params),
                            hashlib.sha256(body).hexdigest()))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def token(secret, parking_id, subject, role, *, method, path, params=None, body=b""):
    now = int(time.time())
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    body = _b64(json.dumps({"iss": ISSUER, "aud": parking_id, "sub": subject, "role": role,
                            "iat": now, "exp": now + LIFETIME_SECONDS,
                            "scope": request_scope_hash(method, path, params, body),
                            "jti": secrets.token_hex(16)}, separators=(",", ":")).encode())
    signature = hmac.new(facility_key(secret, parking_id).encode(), f"{head}.{body}".encode(), hashlib.sha256)
    return f"{head}.{body}.{_b64(signature.digest())}"
