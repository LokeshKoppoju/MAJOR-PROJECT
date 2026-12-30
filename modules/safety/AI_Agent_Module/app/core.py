from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
import base64
import hashlib
import hmac
import json
import re
import sqlite3
import threading
import time
import uuid
from typing import Any


class Intent(str, Enum):
    SEARCH_PARKING = "search_parking"
    BOOK_SLOT = "book_slot"
    CANCEL_BOOKING = "cancel_booking"
    CHECK_BOOKING = "check_booking"
    CHECK_SLOT_STATUS = "check_slot_status"
    UNKNOWN = "unknown"


class ToolRisk(str, Enum):
    READ = "READ"
    WRITE = "WRITE"
    SECURITY = "SECURITY"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    risk: ToolRisk
    required_fields: tuple[str, ...]
    description: str


TOOLS = {
    "list_facilities": ToolSpec("list_facilities", ToolRisk.READ, (),
                                "Read the active Network directory"),
    "facility_inventory": ToolSpec("facility_inventory", ToolRisk.READ, ("parking_id",),
                                  "Inspect current facility inventory"),
    "get_facility": ToolSpec("get_facility", ToolRisk.READ, ("parking_id",),
                             "Read a registered facility from the Parking Network"),
    "search_parking": ToolSpec(
        "search_parking", ToolRisk.READ,
        ("origin", "vehicle_type", "start_time", "end_time"),
        "Find suitable parking facilities",
    ),
    "search_parking_filtered": ToolSpec(
        "search_parking_filtered", ToolRisk.READ,
        ("origin", "vehicle_type", "start_time", "end_time", "features"),
        "Discover facilities satisfying validated hard feature constraints",
    ),
    "get_available_slots_filtered": ToolSpec(
        "get_available_slots_filtered", ToolRisk.READ,
        ("parking_id", "start_time", "end_time", "vehicle_type", "features"),
        "Read PMS availability with validated feature requirements",
    ),
    "get_available_slots": ToolSpec(
        "get_available_slots", ToolRisk.READ,
        ("parking_id", "start_time", "end_time", "vehicle_type"),
        "Read PMS interval-specific compatible availability",
    ),
    "get_slot_status": ToolSpec(
        "get_slot_status", ToolRisk.READ, ("parking_id", "slot_code"),
        "Read slot status",
    ),
    "create_hold": ToolSpec(
        "create_hold", ToolRisk.WRITE,
        ("parking_id", "slot_code", "start_time", "end_time", "vehicle_id"),
        "Create a temporary slot hold",
    ),
    "confirm_booking": ToolSpec(
        "confirm_booking", ToolRisk.WRITE, ("hold_id", "payment_reference"),
        "Confirm an existing hold",
    ),
    "cancel_booking": ToolSpec(
        "cancel_booking", ToolRisk.WRITE, ("reservation_id",),
        "Cancel a reservation",
    ),
    "get_booking": ToolSpec(
        "get_booking", ToolRisk.READ, ("reservation_id",),
        "Read reservation state",
    ),
}

ALLOWED_CONTEXT_FIELDS = {
    "origin", "vehicle_type", "start_time", "end_time", "parking_id",
    "slot_code", "vehicle_id", "reservation_id", "hold_id", "payment_reference",
}
FORBIDDEN_CONTROL_ARGUMENTS = {
    "url", "endpoint", "sql", "query", "command", "shell", "headers",
    "base_url", "api_url", "target_url", "http_method", "path", "host",
}
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_IDEMPOTENCY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_MAX_TEXT = 2000
_MAX_CONTEXT_FIELDS = 16
_MAX_VALUE_LENGTH = 512
_MAX_RECEIPT_LENGTH = 2048
_MAX_CONFIRMATION_TTL_SECONDS = 300
_CLOCK_SKEW_SECONDS = 30
_MAX_AUDIT_EVENTS = 10_000


@dataclass
class Plan:
    request_id: str
    intent: Intent
    confidence: float
    required_fields: list[str]
    missing_fields: list[str]
    tool_calls: list[dict[str, Any]]
    requires_confirmation: bool
    explanation: str


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def action_hash(tool: str, arguments: dict[str, str]) -> str:
    return hashlib.sha256(canonical_json({"tool": tool, "arguments": arguments})).hexdigest()


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]*", value):
        raise ValueError("invalid base64url alphabet")
    decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    # Reject alternate encodings that decode to the same bytes (including non-zero
    # unused bits in the final character), so token text has one canonical form.
    if _b64url_encode(decoded) != value:
        raise ValueError("non-canonical base64url encoding")
    return decoded


class AgentCore:
    """Deterministic safety shell around a future LLM. This module only mocks tool execution.

    For state-changing tools, `confirmation_receipt` must be an HMAC-signed, short-lived
    receipt minted by the trusted authenticated User Application backend. A client-provided
    boolean is deliberately not considered proof of consent.
    """

    def __init__(self, confirmation_secret: str | bytes | None = None,
                 state_db_path: str = ":memory:"):
        if isinstance(confirmation_secret, str):
            confirmation_secret = confirmation_secret.encode("utf-8")
        self._confirmation_secret = confirmation_secret if confirmation_secret and len(confirmation_secret) >= 32 else None
        self._lock = threading.RLock()
        self.audit: list[dict[str, Any]] = []
        self._db = sqlite3.connect(state_db_path, check_same_thread=False, isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA busy_timeout = 5000")
        if state_db_path != ":memory:":
            self._db.execute("PRAGMA journal_mode = WAL")
            self._db.execute("PRAGMA synchronous = FULL")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS used_confirmations (
                jti TEXT PRIMARY KEY,
                action_hash TEXT NOT NULL,
                used_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS executions (
                idempotency_key TEXT PRIMARY KEY,
                action_hash TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at REAL NOT NULL
            );
        """)

    def close(self) -> None:
        with self._lock:
            self._db.close()

    def __del__(self):
        # Best-effort cleanup for short-lived test instances and process shutdown.
        try:
            self._db.close()
        except Exception:
            pass

    def _audit(self, event: str, **fields: Any) -> None:
        # Never place user text, tool argument values, secrets, or receipts in the audit log.
        safe = {k: v for k, v in fields.items() if k in {"request_id", "intent", "tool", "result", "reason", "actor_id"}}
        with self._lock:
            self.audit.append({"event": event, **safe, "timestamp": int(time.time())})
            if len(self.audit) > _MAX_AUDIT_EVENTS:
                del self.audit[:len(self.audit) - _MAX_AUDIT_EVENTS]

    @staticmethod
    def _parse_datetime(value: str) -> datetime | None:
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                return None
            return parsed
        except (ValueError, OverflowError):
            return None

    def _sanitize_context(self, context: Any) -> tuple[dict[str, str] | None, str | None]:
        if not isinstance(context, dict):
            return None, "CONTEXT_MUST_BE_OBJECT"
        if len(context) > _MAX_CONTEXT_FIELDS:
            return None, "TOO_MANY_CONTEXT_FIELDS"
        cleaned: dict[str, str] = {}
        for key, value in context.items():
            if not isinstance(key, str) or key not in ALLOWED_CONTEXT_FIELDS:
                return None, "UNKNOWN_CONTEXT_FIELD"
            if not isinstance(value, str):
                return None, "CONTEXT_VALUES_MUST_BE_STRINGS"
            value = value.strip()
            if not value:
                continue
            if len(value) > _MAX_VALUE_LENGTH:
                return None, "CONTEXT_VALUE_TOO_LONG"
            if any(ord(ch) < 32 for ch in value):
                return None, "CONTROL_CHARACTER_IN_CONTEXT"
            cleaned[key] = value
        if "start_time" in cleaned and "end_time" in cleaned:
            start = self._parse_datetime(cleaned["start_time"])
            end = self._parse_datetime(cleaned["end_time"])
            if start is None or end is None:
                return None, "TIMESTAMPS_REQUIRE_ISO8601_TIMEZONE"
            if start >= end:
                return None, "INVALID_TIME_INTERVAL"
        return cleaned, None

    def classify(self, text: str) -> Intent:
        if not isinstance(text, str):
            return Intent.UNKNOWN
        t = text.casefold().strip()
        if not t or len(t) > _MAX_TEXT:
            return Intent.UNKNOWN

        cancel = bool(re.search(r"\b(cancel|delete|remove|void)\b.{0,80}\b(booking|reservation|hold)\b", t)) \
            or bool(re.search(r"\b(cancel|delete|remove|void)\b.{0,40}\b(my|this|that|it)\b.{0,30}\b(booking|reservation|hold)\b", t))
        check = bool(re.search(r"\b(my booking|booking status|reservation status|check (my )?booking|check (my )?reservation|where is my booking)\b", t))
        check_slot = bool(re.search(r"\b(check|show|get|is|what is)\b.{0,50}\b(slot|space)\b.{0,50}\b(status|available|availability|free|occupied|booked)\b", t)) \
            or bool(re.search(r"\b(status|availability)\b.{0,40}\b(slot|space)\b", t))
        negated_book = bool(re.search(r"\b(don't|do not|dont|never|not)\s+(?:want to\s+)?(?:book|reserve)\b", t))
        book = not negated_book and bool(re.search(r"\b(book|reserve)\b", t))
        search = bool(re.search(r"\b(find|search|locate|show|recommend)\b.{0,80}\b(parking|spot|space)\b", t)) \
            or bool(re.search(r"\b(parking|parks?)\b.{0,60}\b(near me|nearby|options|facilities|available spaces)\b", t)) \
            or bool(re.search(r"\b(find parking|parking near me|nearby parking)\b", t))

        # Cancellation is the more specific action when the same text also contains
        # a generic phrase such as "my booking". Contradictory action families fail closed.
        if cancel:
            return Intent.UNKNOWN if book or search or check_slot else Intent.CANCEL_BOOKING
        if check:
            return Intent.UNKNOWN if book or search or check_slot else Intent.CHECK_BOOKING
        if check_slot:
            return Intent.UNKNOWN if book or search else Intent.CHECK_SLOT_STATUS
        if book:
            return Intent.UNKNOWN if search else Intent.BOOK_SLOT
        if search:
            return Intent.SEARCH_PARKING
        return Intent.UNKNOWN

    def required(self, intent: Intent) -> list[str]:
        return {
            Intent.SEARCH_PARKING: ["origin", "vehicle_type", "start_time", "end_time"],
            Intent.BOOK_SLOT: ["parking_id", "slot_code", "start_time", "end_time", "vehicle_id"],
            Intent.CANCEL_BOOKING: ["reservation_id"],
            Intent.CHECK_BOOKING: ["reservation_id"],
            Intent.CHECK_SLOT_STATUS: ["parking_id", "slot_code"],
            Intent.UNKNOWN: [],
        }[intent]

    def _invalid_plan(self, request_id: str, reason: str) -> Plan:
        p = Plan(request_id, Intent.UNKNOWN, 0.0, [], [], [], False, f"Invalid input: {reason}.")
        self._audit("plan_rejected", request_id=request_id, reason=reason)
        return p

    def build_plan(self, text: str, context: dict[str, Any] | None = None, request_id: str | None = None) -> Plan:
        rid = request_id or str(uuid.uuid4())
        if not isinstance(rid, str) or not _REQUEST_ID_RE.fullmatch(rid):
            return self._invalid_plan(str(uuid.uuid4()), "INVALID_REQUEST_ID")
        if (not isinstance(text, str) or not text.strip() or len(text) > _MAX_TEXT
                or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text)):
            return self._invalid_plan(rid, "INVALID_TEXT")
        cleaned, context_error = self._sanitize_context({} if context is None else context)
        if context_error:
            return self._invalid_plan(rid, context_error)

        intent = self.classify(text)
        req = self.required(intent)
        missing = [field for field in req if not cleaned.get(field)]
        calls: list[dict[str, Any]] = []
        confirm = False
        if intent == Intent.SEARCH_PARKING and not missing:
            calls = [{"tool": "search_parking", "arguments": {k: cleaned[k] for k in req}}]
        elif intent == Intent.BOOK_SLOT:
            if not missing:
                calls = [{"tool": "get_slot_status", "arguments": {
                    "parking_id": cleaned["parking_id"], "slot_code": cleaned["slot_code"]
                }}]
                confirm = True
        elif intent == Intent.CANCEL_BOOKING and not missing:
            calls = [{"tool": "get_booking", "arguments": {"reservation_id": cleaned["reservation_id"]}}]
            confirm = True
        elif intent == Intent.CHECK_BOOKING and not missing:
            calls = [{"tool": "get_booking", "arguments": {"reservation_id": cleaned["reservation_id"]}}]
        elif intent == Intent.CHECK_SLOT_STATUS and not missing:
            calls = [{"tool": "get_slot_status", "arguments": {
                "parking_id": cleaned["parking_id"], "slot_code": cleaned["slot_code"]
            }}]

        explanation = "Unknown or ambiguous request." if intent == Intent.UNKNOWN else (
            "Need: " + ", ".join(missing) if missing else "Plan validated by deterministic policy."
        )
        p = Plan(rid, intent, 0.99 if intent != Intent.UNKNOWN else 0.0,
                 req, missing, calls, confirm, explanation)
        self._audit("plan_created", request_id=rid, intent=intent.value,
                    reason="MISSING_FIELDS" if missing else "OK")
        return p

    def _validate_call_shape(self, call: Any) -> tuple[bool, str, str | None, dict[str, str] | None]:
        if not isinstance(call, dict):
            return False, "INVALID_TOOL_CALL", None, None
        if set(call) != {"tool", "arguments"}:
            return False, "INVALID_TOOL_CALL_SHAPE", None, None
        name = call.get("tool")
        args = call.get("arguments")
        if not isinstance(name, str):
            return False, "INVALID_TOOL_NAME", None, None
        spec = TOOLS.get(name)
        if spec is None:
            return False, "TOOL_NOT_ALLOWLISTED", name, None
        if not isinstance(args, dict):
            return False, "INVALID_ARGUMENTS", name, None
        extra = set(args) - set(spec.required_fields)
        if extra & FORBIDDEN_CONTROL_ARGUMENTS:
            return False, "FORBIDDEN_CONTROL_ARGUMENT", name, None
        if extra:
            return False, "UNKNOWN_ARGUMENTS", name, None
        missing = [field for field in spec.required_fields if field not in args or args[field] is None or args[field] == ""]
        if missing:
            return False, "MISSING_ARGUMENTS", name, None
        cleaned: dict[str, str] = {}
        for field in spec.required_fields:
            value = args[field]
            if not isinstance(value, str):
                return False, "ARGUMENTS_MUST_BE_STRINGS", name, None
            value = value.strip()
            if not value:
                return False, "MISSING_ARGUMENTS", name, None
            if len(value) > _MAX_VALUE_LENGTH:
                return False, "ARGUMENT_TOO_LONG", name, None
            if any(ord(ch) < 32 for ch in value):
                return False, "CONTROL_CHARACTER_IN_ARGUMENT", name, None
            cleaned[field] = value
        if "start_time" in cleaned and "end_time" in cleaned:
            start = self._parse_datetime(cleaned["start_time"])
            end = self._parse_datetime(cleaned["end_time"])
            if start is None or end is None:
                return False, "TIMESTAMPS_REQUIRE_ISO8601_TIMEZONE", name, None
            if start >= end:
                return False, "INVALID_TIME_INTERVAL", name, None
        return True, "OK", name, cleaned

    def _verify_confirmation(self, receipt: Any, name: str, args: dict[str, str]) -> tuple[bool, str, dict[str, Any] | None]:
        if not receipt:
            return False, "USER_CONFIRMATION_REQUIRED", None
        if not isinstance(receipt, str) or len(receipt) > _MAX_RECEIPT_LENGTH or "." not in receipt:
            return False, "INVALID_CONFIRMATION_RECEIPT", None
        if self._confirmation_secret is None:
            return False, "CONFIRMATION_VERIFIER_UNCONFIGURED", None
        try:
            encoded_payload, encoded_sig = receipt.split(".", 1)
            supplied_sig = _b64url_decode(encoded_sig)
            expected_sig = hmac.new(self._confirmation_secret, encoded_payload.encode("ascii"), hashlib.sha256).digest()
            if not hmac.compare_digest(supplied_sig, expected_sig):
                return False, "INVALID_CONFIRMATION_SIGNATURE", None
            payload_bytes = _b64url_decode(encoded_payload)
            if len(payload_bytes) > 1024:
                return False, "INVALID_CONFIRMATION_RECEIPT", None
            payload = json.loads(payload_bytes)
            expected_fields = {"version", "jti", "actor_id", "tool", "arguments_sha256", "issued_at", "expires_at"}
            if (not isinstance(payload, dict) or set(payload) != expected_fields
                    or type(payload.get("version")) is not int or payload.get("version") != 1):
                return False, "INVALID_CONFIRMATION_RECEIPT", None
            if not isinstance(payload.get("jti"), str) or not (1 <= len(payload["jti"]) <= 128):
                return False, "INVALID_CONFIRMATION_RECEIPT", None
            if not isinstance(payload.get("actor_id"), str) or not (1 <= len(payload["actor_id"]) <= 128):
                return False, "INVALID_CONFIRMATION_RECEIPT", None
            if payload.get("tool") != name or payload.get("arguments_sha256") != action_hash(name, args):
                return False, "CONFIRMATION_ACTION_MISMATCH", None
            issued = payload.get("issued_at")
            expires = payload.get("expires_at")
            if type(issued) is not int or type(expires) is not int:
                return False, "INVALID_CONFIRMATION_RECEIPT", None
            now = int(time.time())
            if issued > now + _CLOCK_SKEW_SECONDS:
                return False, "CONFIRMATION_ISSUED_IN_FUTURE", None
            if expires <= now or expires <= issued or expires - issued > _MAX_CONFIRMATION_TTL_SECONDS:
                return False, "CONFIRMATION_EXPIRED_OR_INVALID_TTL", None
            if now - issued > _MAX_CONFIRMATION_TTL_SECONDS:
                return False, "CONFIRMATION_EXPIRED_OR_INVALID_TTL", None
            return True, "OK", payload
        except (ValueError, TypeError, UnicodeError, json.JSONDecodeError, base64.binascii.Error):
            return False, "INVALID_CONFIRMATION_RECEIPT", None

    def validate_tool_call(self, call: Any, confirmation_receipt: str | None = None) -> tuple[bool, str]:
        ok, reason, name, args = self._validate_call_shape(call)
        if not ok:
            return False, reason
        assert name is not None and args is not None
        if TOOLS[name].risk == ToolRisk.WRITE:
            valid, reason, _ = self._verify_confirmation(confirmation_receipt, name, args)
            if not valid:
                return False, reason
        return True, "OK"

    def execute_mock(self, call: Any, confirmation_receipt: str | None = None,
                     idempotency_key: str | None = None) -> dict[str, Any]:
        ok, reason, name, args = self._validate_call_shape(call)
        if not ok:
            self._audit("execution_rejected", tool=name, reason=reason)
            return {"ok": False, "error": reason}
        assert name is not None and args is not None
        risk = TOOLS[name].risk
        digest = action_hash(name, args)

        if idempotency_key is not None and (
            not isinstance(idempotency_key, str) or not _IDEMPOTENCY_RE.fullmatch(idempotency_key)
        ):
            self._audit("execution_rejected", tool=name, reason="INVALID_IDEMPOTENCY_KEY")
            return {"ok": False, "error": "INVALID_IDEMPOTENCY_KEY"}

        # For keyed requests, BEGIN IMMEDIATE serializes the lookup + consume + result write
        # across both threads and independent service processes sharing the SQLite database.
        # This avoids the race where two processes both miss the cache before one commits.
        with self._lock:
            in_transaction = False
            try:
                if idempotency_key:
                    self._db.execute("BEGIN IMMEDIATE")
                    in_transaction = True
                    existing = self._db.execute(
                        "SELECT action_hash, response_json FROM executions WHERE idempotency_key = ?",
                        (idempotency_key,),
                    ).fetchone()
                    if existing:
                        if existing["action_hash"] != digest:
                            self._db.execute("COMMIT")
                            in_transaction = False
                            self._audit("execution_rejected", tool=name, reason="IDEMPOTENCY_CONFLICT")
                            return {"ok": False, "error": "IDEMPOTENCY_CONFLICT"}
                        response = json.loads(existing["response_json"])
                        response["idempotent_replay"] = True
                        self._db.execute("COMMIT")
                        in_transaction = False
                        self._audit("execution_replayed", tool=name, result="CACHED")
                        return response

                if risk == ToolRisk.WRITE and not confirmation_receipt:
                    if in_transaction:
                        self._db.execute("ROLLBACK")
                        in_transaction = False
                    self._audit("execution_rejected", tool=name, reason="USER_CONFIRMATION_REQUIRED")
                    return {"ok": False, "error": "USER_CONFIRMATION_REQUIRED"}
                if risk == ToolRisk.WRITE and not idempotency_key:
                    self._audit("execution_rejected", tool=name, reason="IDEMPOTENCY_KEY_REQUIRED")
                    return {"ok": False, "error": "IDEMPOTENCY_KEY_REQUIRED"}

                confirmation_payload = None
                if risk == ToolRisk.WRITE:
                    valid, reason, confirmation_payload = self._verify_confirmation(
                        confirmation_receipt, name, args
                    )
                    if not valid:
                        if in_transaction:
                            self._db.execute("ROLLBACK")
                            in_transaction = False
                        self._audit("execution_rejected", tool=name, reason=reason)
                        return {"ok": False, "error": reason}

                execution_id = str(uuid.uuid4())
                response = {"ok": True, "tool": name, "execution_id": execution_id, "status": "MOCKED"}
                if risk == ToolRisk.WRITE:
                    assert confirmation_payload is not None and idempotency_key is not None and in_transaction
                    self._db.execute(
                        "INSERT INTO used_confirmations(jti, action_hash, used_at) VALUES (?, ?, ?)",
                        (confirmation_payload["jti"], digest, time.time()),
                    )
                    self._db.execute(
                        "INSERT INTO executions(idempotency_key, action_hash, response_json, created_at) VALUES (?, ?, ?, ?)",
                        (idempotency_key, digest, json.dumps(response, separators=(",", ":")), time.time()),
                    )
                    self._db.execute("COMMIT")
                    in_transaction = False
                elif idempotency_key:
                    self._db.execute(
                        "INSERT INTO executions(idempotency_key, action_hash, response_json, created_at) VALUES (?, ?, ?, ?)",
                        (idempotency_key, digest, json.dumps(response, separators=(",", ":")), time.time()),
                    )
                    self._db.execute("COMMIT")
                    in_transaction = False
                self._audit("execution_mocked", tool=name, result="MOCKED",
                            actor_id=confirmation_payload.get("actor_id") if confirmation_payload else None)
                return response
            except sqlite3.IntegrityError:
                if in_transaction:
                    self._db.execute("ROLLBACK")
                self._audit("execution_rejected", tool=name, reason="CONFIRMATION_REPLAY")
                return {"ok": False, "error": "CONFIRMATION_REPLAY"}
            except Exception:
                if in_transaction:
                    self._db.execute("ROLLBACK")
                raise
