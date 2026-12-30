from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .models import AuditEvent, FacilityCredential, Operator, OperatorCredential

_AUDIT_LOCK = threading.Lock()
_FERNET: Fernet | None = None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_opaque_token(prefix: str = "") -> str:
    value = base64.urlsafe_b64encode(os.urandom(36)).decode("ascii").rstrip("=")
    return f"{prefix}{value}"


def get_fernet() -> Fernet:
    global _FERNET
    if _FERNET is not None:
        return _FERNET
    key = settings.encryption_key
    if not key:
        key_path = Path.cwd() / "runtime_data" / "network" / "fernet.key"
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if key_path.exists():
            key = key_path.read_text(encoding="ascii").strip()
        else:
            key = Fernet.generate_key().decode("ascii")
            key_path.write_text(key, encoding="ascii")
            try:
                key_path.chmod(0o600)
            except OSError:
                pass
    _FERNET = Fernet(key.encode("ascii"))
    return _FERNET


def encrypt_secret(secret: str) -> str:
    return get_fernet().encrypt(secret.encode("utf-8")).decode("ascii")


def decrypt_secret(ciphertext: str) -> str:
    return get_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")


def sign_pms_request(
    secret: str,
    *,
    timestamp: str,
    request_id: str,
    method: str,
    path: str,
    body: bytes,
) -> str:
    body_hash = hashlib.sha256(body).hexdigest()
    canonical = "\n".join(
        [timestamp, request_id, method.upper(), path, body_hash]
    ).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


def verify_pms_signature(
    secret: str,
    signature: str,
    *,
    timestamp: str,
    request_id: str,
    method: str,
    path: str,
    body: bytes,
) -> bool:
    expected = sign_pms_request(
        secret,
        timestamp=timestamp,
        request_id=request_id,
        method=method,
        path=path,
        body=body,
    )
    return hmac.compare_digest(expected, signature)


def write_audit(
    db: Session,
    *,
    event_type: str,
    actor_type: str,
    actor_id: str | None,
    request_id: str | None,
    result: str,
    metadata: dict[str, Any] | None = None,
    parking_id: str | None = None,
) -> AuditEvent:
    safe_metadata = metadata or {}
    with _AUDIT_LOCK:
        previous = db.scalar(
            select(AuditEvent).order_by(AuditEvent.sequence_no.desc()).limit(1)
        )
        previous_hash = previous.event_hash if previous else None
        event_id = str(uuid4())
        timestamp = utcnow()
        canonical_record = {
            "audit_id": event_id,
            "event_type": event_type,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "parking_id": parking_id,
            "request_id": request_id,
            "timestamp": timestamp.isoformat(),
            "result": result,
            "metadata": safe_metadata,
            "previous_hash": previous_hash,
        }
        serialized = json.dumps(canonical_record, sort_keys=True, separators=(",", ":"), default=str)
        event_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        event = AuditEvent(
            audit_id=event_id,
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            parking_id=parking_id,
            request_id=request_id,
            timestamp=timestamp,
            result=result,
            metadata_json=safe_metadata,
            previous_hash=previous_hash,
            event_hash=event_hash,
        )
        db.add(event)
        db.flush()
        return event


def verify_audit_chain(events: list[AuditEvent]) -> bool:
    previous_hash: str | None = None
    for event in sorted(events, key=lambda row: row.sequence_no):
        canonical_record = {
            "audit_id": event.audit_id,
            "event_type": event.event_type,
            "actor_type": event.actor_type,
            "actor_id": event.actor_id,
            "parking_id": event.parking_id,
            "request_id": event.request_id,
            "timestamp": ensure_aware_utc(event.timestamp).isoformat(),
            "result": event.result,
            "metadata": event.metadata_json or {},
            "previous_hash": previous_hash,
        }
        serialized = json.dumps(canonical_record, sort_keys=True, separators=(",", ":"), default=str)
        expected = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        if event.previous_hash != previous_hash or not hmac.compare_digest(expected, event.event_hash):
            return False
        previous_hash = event.event_hash
    return True


def authenticate_operator(db: Session, token: str | None) -> Operator | None:
    if not token:
        return None
    credential = db.scalar(
        select(OperatorCredential).where(
            OperatorCredential.token_hash == token_hash(token),
            OperatorCredential.status == "ACTIVE",
        )
    )
    if credential is None:
        return None
    operator = db.get(Operator, credential.operator_id)
    if operator is None or operator.status != "ACTIVE":
        return None
    credential.last_used_at = utcnow()
    return operator


def parse_bearer(authorization: str | None) -> str | None:
    if not authorization:
        return None
    scheme, sep, value = authorization.partition(" ")
    if not sep or scheme.lower() != "bearer" or not value.strip():
        return None
    return value.strip()


def validate_request_id(value: str | None) -> str:
    if value and len(value) <= 100 and re.fullmatch(r"[A-Za-z0-9._-]+", value):
        return value
    return f"req_{uuid4().hex}"
