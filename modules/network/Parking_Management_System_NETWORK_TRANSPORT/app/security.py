from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
from datetime import datetime, timezone
from dataclasses import dataclass
from typing import Any

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .models import GatewayServiceTokenUse

bearer = HTTPBearer(auto_error=False)
ALLOWED_ROLES = {"CUSTOMER", "STAFF", "ADMIN", "DEVICE"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def create_token(subject: str, role: str, ttl_minutes: int | None = None) -> str:
    if role not in ALLOWED_ROLES:
        raise ValueError("Invalid role")
    now = int(time.time())
    payload = {"sub": subject, "role": role, "iss": settings.jwt_issuer,
               "iat": now, "exp": now + int((ttl_minutes or settings.jwt_ttl_minutes) * 60),
               "jti": secrets.token_hex(12)}
    header = {"alg": "HS256", "typ": "JWT"}
    unsigned = f"{_b64(json.dumps(header, separators=(',', ':')).encode())}.{_b64(json.dumps(payload, separators=(',', ':')).encode())}"
    signature = hmac.new(settings.jwt_secret.encode(), unsigned.encode(), hashlib.sha256).digest()
    return f"{unsigned}.{_b64(signature)}"


def _decode_gateway_token(header_part: str, payload_part: str, signature_part: str) -> dict[str, Any]:
    """Short-lived identity asserted by the ParkFlow gateway for this facility only."""
    key = os.getenv("PARKFLOW_SERVICE_KEY", "")
    if len(key) < 32:
        raise ValueError("Gateway identity is not enabled")
    expected = hmac.new(key.encode(), f"{header_part}.{payload_part}".encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _unb64(signature_part)):
        raise ValueError("Signature mismatch")
    if json.loads(_unb64(header_part)).get("alg") != "HS256":
        raise ValueError("Unsupported token algorithm")
    payload = json.loads(_unb64(payload_part))
    now = int(time.time())
    issued, expires = int(payload.get("iat", 0)), int(payload.get("exp", 0))
    if payload.get("aud") != settings.facility_id:
        raise ValueError("Token is for another facility")
    if not payload.get("sub") or payload.get("role") not in {"CUSTOMER", "STAFF"}:
        raise ValueError("Missing/invalid subject or role")
    jti = payload.get("jti")
    if not isinstance(jti, str) or not re.fullmatch(r"[a-f0-9]{32}", jti):
        raise ValueError("Missing or invalid one-use token ID")
    if expires <= now or issued > now + 30 or expires - issued > 60:
        raise ValueError("Expired or over-long token")
    return payload


def decode_token(token: str) -> dict[str, Any]:
    try:
        header_part, payload_part, signature_part = token.split(".")
        if json.loads(_unb64(payload_part)).get("iss") == "parkflow-gateway":
            return _decode_gateway_token(header_part, payload_part, signature_part)
        unsigned = f"{header_part}.{payload_part}"
        expected = hmac.new(settings.jwt_secret.encode(), unsigned.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _unb64(signature_part)):
            raise ValueError("Signature mismatch")
        header = json.loads(_unb64(header_part))
        payload = json.loads(_unb64(payload_part))
        if header.get("alg") != "HS256":
            raise ValueError("Unsupported token algorithm")
        if payload.get("iss") != settings.jwt_issuer:
            raise ValueError("Incorrect issuer")
        if not payload.get("sub") or payload.get("role") not in ALLOWED_ROLES:
            raise ValueError("Missing/invalid subject or role")
        if int(payload.get("exp", 0)) <= int(time.time()):
            raise ValueError("Expired token")
        return payload
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid or expired access token") from exc


@dataclass(frozen=True)
class Principal:
    subject: str
    role: str


async def current_principal(request: Request,
                            credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
                            db: Session = Depends(get_db)) -> Principal:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(status_code=401, detail="Bearer token required")
    payload = decode_token(credentials.credentials)
    if payload.get("iss") == "parkflow-gateway":
        # Service identities are bound to one method, path/query and exact body.
        # A captured token cannot be replayed against a different operation.
        raw_body = await request.body()
        from hashlib import sha256
        query = request.url.query
        target = request.url.path + (("?" + query) if query else "")
        canonical = "\n".join((request.method.upper(), target, sha256(raw_body).hexdigest()))
        expected_scope = sha256(canonical.encode("utf-8")).hexdigest()
        supplied_scope = payload.get("scope")
        if not isinstance(supplied_scope, str) or not hmac.compare_digest(supplied_scope, expected_scope):
            raise HTTPException(status_code=401, detail="Service credential request scope mismatch")
        # Service tokens are minted once per outbound HTTP request. Persisting
        # the JTI makes captured bearer tokens unusable a second time, including
        # across workers and process restarts. Expired rows are safe to prune.
        now = int(time.time())
        try:
            db.query(GatewayServiceTokenUse).filter(
                GatewayServiceTokenUse.expires_at < datetime.fromtimestamp(now, timezone.utc).replace(tzinfo=None)
            ).delete(synchronize_session=False)
            db.add(GatewayServiceTokenUse(
                jti=payload["jti"],
                expires_at=datetime.fromtimestamp(int(payload["exp"]), timezone.utc).replace(tzinfo=None),
            ))
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(status_code=401, detail="Service credential replay rejected") from None
        except Exception:
            db.rollback()
            raise HTTPException(status_code=503, detail="Service identity replay protection unavailable") from None
    return Principal(subject=str(payload["sub"]), role=str(payload["role"]))


def require_roles(*roles: str):
    allowed = set(roles)

    def dependency(principal: Principal = Depends(current_principal)) -> Principal:
        if principal.role not in allowed:
            raise HTTPException(status_code=403, detail="Insufficient permissions")
        return principal
    return dependency


def optional_principal(credentials: HTTPAuthorizationCredentials | None = Depends(bearer)) -> Principal | None:
    if credentials is None or credentials.scheme.lower() != "bearer":
        return None
    payload = decode_token(credentials.credentials)
    return Principal(subject=str(payload["sub"]), role=str(payload["role"]))




NETWORK_HEADER_KEY_ID = "X-PMS-Key-ID"
NETWORK_HEADER_TIMESTAMP = "X-PMS-Timestamp"
NETWORK_HEADER_NONCE = "X-PMS-Nonce"
NETWORK_HEADER_SIGNATURE = "X-PMS-Signature"
NETWORK_HEADER_FACILITY_REF = "X-PMS-Facility-Ref"


def _network_credentials() -> dict[str, str]:
    credentials = {settings.network_credential_id: settings.network_credential_secret}
    if settings.network_previous_credential_id and settings.network_previous_credential_secret:
        credentials[settings.network_previous_credential_id] = settings.network_previous_credential_secret
    return credentials


def sign_pms_request(secret: str, *, timestamp: str, request_id: str, method: str, path: str, body: bytes) -> str:
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = "\n".join([timestamp, request_id, method.upper(), path, body_hash]).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def verify_network_request_signature(*, key_id: str, signature: str, timestamp: str, request_id: str, method: str, path: str, body: bytes) -> bool:
    secret = _network_credentials().get(key_id)
    if not secret:
        return False
    try:
        supplied_ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    now = int(time.time())
    if abs(now - supplied_ts) > settings.network_request_ttl_seconds:
        return False
    if not request_id or len(request_id) > 100 or not re.fullmatch(r"[A-Za-z0-9._-]+", request_id):
        return False
    expected = sign_pms_request(
        secret, timestamp=timestamp, request_id=request_id, method=method, path=path, body=body
    )
    return hmac.compare_digest(expected, signature)


def network_credential_valid(key_id: str) -> bool:
    return key_id in _network_credentials()
