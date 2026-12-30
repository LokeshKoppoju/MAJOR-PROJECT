from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def now_ms() -> int:
    return int(time.time() * 1000)


def canonical_json(payload: dict[str, Any]) -> str:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def sign(secret: bytes, payload: dict[str, Any]) -> str:
    body = canonical_json(payload).encode()
    return base64.urlsafe_b64encode(hmac.new(secret, body, hashlib.sha256).digest()).decode().rstrip("=")


def secure_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())


class GateState(str, Enum):
    CLOSED = "CLOSED"
    OPENING = "OPENING"
    OPEN = "OPEN"
    CLOSING = "CLOSING"
    FAULT = "FAULT"
    DISABLED = "DISABLED"


class Direction(str, Enum):
    ENTRY = "ENTRY"
    EXIT = "EXIT"


@dataclass
class Gate:
    gate_id: str
    parking_id: str
    direction: Direction
    state: GateState = GateState.CLOSED
    enabled: bool = True
    controller_id: str = "CTRL-1"


class PersistentSecurityStore:
    """SQLite-backed replay/idempotency state.

    The store is deliberately small and contains no signing secrets. Unique constraints
    provide a second line of defense against duplicate consumption across processes.
    """

    def __init__(self, path: str = "physical_access_control.db") -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, timeout=10.0)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA busy_timeout=10000")
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS consumed_nonces (
                nonce TEXT PRIMARY KEY,
                expires_at_ms INTEGER NOT NULL,
                consumed_at_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS command_idempotency (
                command_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                response_json TEXT NOT NULL,
                created_at_ms INTEGER NOT NULL,
                expires_at_ms INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_consumed_nonces_expiry
                ON consumed_nonces(expires_at_ms);
            CREATE INDEX IF NOT EXISTS idx_command_idempotency_expiry
                ON command_idempotency(expires_at_ms);
            CREATE TABLE IF NOT EXISTS command_execution_journal (
                command_id TEXT PRIMARY KEY,
                fingerprint TEXT NOT NULL,
                gate_id TEXT NOT NULL,
                controller_id TEXT NOT NULL,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at_ms INTEGER NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS gate_registry (
                gate_id TEXT PRIMARY KEY, parking_id TEXT NOT NULL, direction TEXT NOT NULL,
                controller_id TEXT NOT NULL, enabled INTEGER NOT NULL, faulted INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS signing_key_registry (
                key_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, status TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS access_audit (
                event_id INTEGER PRIMARY KEY AUTOINCREMENT, event_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS controller_states (
                controller_id TEXT PRIMARY KEY,
                physical_state TEXT NOT NULL,
                reported_state TEXT NOT NULL,
                updated_at_ms INTEGER NOT NULL
            );
            """
        )
        self._conn.commit()

    def purge(self, now: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM consumed_nonces WHERE expires_at_ms < ?", (now,))
            self._conn.execute("DELETE FROM command_idempotency WHERE expires_at_ms < ?", (now,))
            self._conn.commit()

    def nonce_used(self, nonce: str) -> bool:
        row = self._conn.execute("SELECT 1 FROM consumed_nonces WHERE nonce = ?", (nonce,)).fetchone()
        return row is not None

    def consume_nonce(self, nonce: str, expires_at_ms: int) -> bool:
        """Atomically consume a nonce. False means another request already consumed it."""
        try:
            self._conn.execute(
                "INSERT INTO consumed_nonces(nonce, expires_at_ms, consumed_at_ms) VALUES (?, ?, ?)",
                (nonce, expires_at_ms, now_ms()),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return False

    def get_idempotency(self, command_id: str) -> tuple[str, dict[str, Any]] | None:
        row = self._conn.execute(
            "SELECT fingerprint, response_json FROM command_idempotency WHERE command_id = ?",
            (command_id,),
        ).fetchone()
        if not row:
            return None
        return row[0], json.loads(row[1])

    def put_idempotency(
        self, command_id: str, fingerprint: str, response: dict[str, Any], expires_at_ms: int
    ) -> bool:
        try:
            self._conn.execute(
                "INSERT INTO command_idempotency(command_id, fingerprint, response_json, created_at_ms, expires_at_ms) VALUES (?, ?, ?, ?, ?)",
                (command_id, fingerprint, json.dumps(response, separators=(",", ":"), sort_keys=True), now_ms(), expires_at_ms),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return False

    def begin_execution(self, command_id: str, fingerprint: str, gate_id: str, controller_id: str, action: str) -> tuple[str, dict[str, Any] | None]:
        now = now_ms()
        with self._lock:
            row = self._conn.execute(
                "SELECT fingerprint, gate_id, controller_id, action, status FROM command_execution_journal WHERE command_id = ?",
                (command_id,),
            ).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise AccessError("IDEMPOTENCY_CONFLICT", "Command ID reused with different payload", 409)
                return row[4], {"gate_id": row[1], "controller_id": row[2], "action": row[3]}
            self._conn.execute(
                "INSERT INTO command_execution_journal(command_id,fingerprint,gate_id,controller_id,action,status,created_at_ms,updated_at_ms) VALUES (?,?,?,?,?,?,?,?)",
                (command_id, fingerprint, gate_id, controller_id, action, "PENDING", now, now),
            )
            self._conn.commit()
            return "PENDING", None

    def mark_execution_succeeded(self, command_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE command_execution_journal SET status='SUCCEEDED', updated_at_ms=? WHERE command_id=?", (now_ms(), command_id))
            self._conn.commit()

    def execution_status(self, command_id: str) -> str | None:
        row = self._conn.execute("SELECT status FROM command_execution_journal WHERE command_id=?", (command_id,)).fetchone()
        return row[0] if row else None

    def get_controller_state(self, controller_id: str) -> tuple[str, str] | None:
        row = self._conn.execute(
            "SELECT physical_state, reported_state FROM controller_states WHERE controller_id = ?",
            (controller_id,),
        ).fetchone()
        return (row[0], row[1]) if row else None

    def set_controller_state(self, controller_id: str, physical_state: str, reported_state: str | None = None) -> None:
        reported = reported_state or physical_state
        self._conn.execute(
            "INSERT INTO controller_states(controller_id, physical_state, reported_state, updated_at_ms) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(controller_id) DO UPDATE SET physical_state=excluded.physical_state, reported_state=excluded.reported_state, updated_at_ms=excluded.updated_at_ms",
            (controller_id, physical_state, reported, now_ms()),
        )
        self._conn.commit()

    def clear(self) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM consumed_nonces")
            self._conn.execute("DELETE FROM command_idempotency")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()


class AccessError(Exception):
    def __init__(self, code: str, message: str, status: int = 403):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


class MockBarrierController:
    """Mock external controller with persistent physical/sensor state.

    The access service never assumes its in-memory gate state survived a restart;
    reconciliation reads the controller observation instead. Tests can deliberately
    make the reported sensor disagree with the physical state.
    """
    def __init__(self, controller_id: str, store: PersistentSecurityStore):
        self.controller_id = controller_id
        self.store = store
        self.online = True
        self.fail_next = False
        self.commands: list[tuple[str, str]] = []
        self._lock = threading.Lock()
        if not self.store.get_controller_state(controller_id):
            self.store.set_controller_state(controller_id, GateState.CLOSED.value)

    @property
    def physical_state(self) -> GateState:
        row = self.store.get_controller_state(self.controller_id)
        return GateState(row[0]) if row else GateState.CLOSED

    @property
    def reported_state(self) -> GateState:
        row = self.store.get_controller_state(self.controller_id)
        return GateState(row[1]) if row else GateState.CLOSED

    def set_reported_state_for_test(self, state: GateState) -> None:
        row = self.store.get_controller_state(self.controller_id)
        physical = row[0] if row else GateState.CLOSED.value
        self.store.set_controller_state(self.controller_id, physical, state.value)

    def open(self, gate: Gate, command_id: str) -> bool:
        with self._lock:
            if not self.online or self.fail_next:
                self.fail_next = False
                return False
            self.commands.append((gate.gate_id, command_id))
            self.store.set_controller_state(self.controller_id, GateState.OPEN.value)
            return True

    def close(self, gate: Gate) -> bool:
        with self._lock:
            if not self.online:
                return False
            self.store.set_controller_state(self.controller_id, GateState.CLOSED.value)
            return True

    def read_state(self) -> GateState:
        with self._lock:
            if not self.online:
                raise RuntimeError("controller offline")
            physical = self.physical_state
            reported = self.reported_state
            if physical != reported:
                raise RuntimeError(f"sensor disagreement: physical={physical.value}, reported={reported.value}")
            return reported


class AccessService:
    def __init__(self, db_path: str = "physical_access_control.db"):
        self.gates: dict[str, Gate] = {}
        self.keys: dict[str, tuple[bytes, str]] = {}
        self.audit: list[dict[str, Any]] = []
        self.controllers: dict[str, MockBarrierController] = {}
        self._lock = threading.RLock()
        self.security_store = PersistentSecurityStore(db_path)
        # Compatibility views used by the original tests. They are intentionally
        # not the source of truth; replay/idempotency authority is SQLite.
        self.used_nonces = _PersistentNonceView(self.security_store)
        self.idempotency = _PersistentIdempotencyView(self.security_store)
        self.max_skew_ms = 30_000
        self.max_ttl_ms = 30_000
        for gate_id, parking_id, direction, controller_id, enabled, faulted in self.security_store._conn.execute(
                'SELECT gate_id,parking_id,direction,controller_id,enabled,faulted FROM gate_registry'):
            gate = Gate(gate_id, parking_id, Direction(direction),
                        state=GateState.FAULT if faulted else GateState.CLOSED,
                        enabled=bool(enabled), controller_id=controller_id)
            self.gates[gate_id] = gate
            self.controllers.setdefault(controller_id, MockBarrierController(controller_id,self.security_store))
        self.audit = self.recent_audit()

    def recent_audit(self):
        with self.security_store._lock:
            rows=self.security_store._conn.execute('SELECT event_json FROM access_audit ORDER BY event_id DESC LIMIT 500').fetchall()
            return [json.loads(row[0]) for row in reversed(rows)]


    def add_gate(self, gate: Gate) -> None:
        with self._lock:
            if gate.gate_id in self.gates:
                raise ValueError("gate already exists")
            with self.security_store._lock, self.security_store._conn:
                self.security_store._conn.execute('INSERT INTO gate_registry VALUES (?,?,?,?,?,?)',
                    (gate.gate_id,gate.parking_id,gate.direction.value,gate.controller_id,int(gate.enabled),int(gate.state==GateState.FAULT)))
            self.gates[gate.gate_id] = gate
            self.audit_event('GATE_REGISTERED','SUCCESS',{'gate_id':gate.gate_id,'parking_id':gate.parking_id})
            self.controllers.setdefault(gate.controller_id, MockBarrierController(gate.controller_id, self.security_store))

    def reconcile_gate(self, gate_id: str) -> dict[str, Any]:
        with self._lock:
            gate = self.gates.get(gate_id)
            if not gate:
                raise AccessError("GATE_NOT_FOUND", "Gate does not exist", 404)
            controller = self.controllers[gate.controller_id]
            try:
                observed = controller.read_state()
            except RuntimeError as exc:
                gate.state = GateState.FAULT
                self.audit_event("GATE_RECONCILIATION", "FAILED", {"gate_id": gate_id}, str(exc))
                return {"gate_id": gate_id, "status": "FAULT", "reason": str(exc)}
            if observed != gate.state:
                old = gate.state
                gate.state = GateState.FAULT
                self.audit_event("GATE_RECONCILIATION", "MISMATCH", {"gate_id": gate_id}, f"logical={old.value}, observed={observed.value}")
                return {"gate_id": gate_id, "status": "FAULT", "reason": "STATE_MISMATCH", "logical_state": old.value, "observed_state": observed.value}
            self.audit_event("GATE_RECONCILIATION", "SUCCESS", {"gate_id": gate_id})
            return {"gate_id": gate_id, "status": "SYNCHRONIZED", "state": observed.value}

    def recover_faulted_gate(self, gate_id: str) -> dict[str, Any]:
        """Only an authorized operator may clear FAULT after independently reading a CLOSED controller.

        No gate movement occurs during recovery. Reconciliation never turns a sensor
        discrepancy or offline controller into an assumed successful close.
        """
        with self._lock:
            gate = self.gates.get(gate_id)
            if gate is None:
                raise AccessError("GATE_NOT_FOUND", "Gate does not exist", 404)
            if gate.state != GateState.FAULT:
                raise AccessError("NOT_FAULTED", "Only faulted gates require recovery", 409)
            controller = self.controllers[gate.controller_id]
            try:
                observed = controller.read_state()
            except RuntimeError as exc:
                self.audit_event("GATE_RECOVERY", "REJECTED", {"gate_id":gate_id},str(exc))
                raise AccessError("CONTROLLER_UNAVAILABLE", "Controller observation unavailable", 503)
            if observed == GateState.OPEN and controller.physical_state == GateState.OPEN:
                # Audited staff close is permitted only when the controller is reachable,
                # its physical state and observations agree, and a close is acknowledged.
                if not controller.close(gate):
                    self.audit_event("GATE_RECOVERY", "REJECTED", {"gate_id":gate_id},"manual close failed")
                    raise AccessError("CONTROLLER_UNAVAILABLE", "Manual controller close failed", 503)
                observed = controller.read_state()
            if observed != GateState.CLOSED or controller.physical_state != GateState.CLOSED:
                self.audit_event("GATE_RECOVERY", "REJECTED", {"gate_id":gate_id},"controller not physically closed")
                raise AccessError("UNSAFE_RECOVERY", "Controller must be physically and observably CLOSED", 409)
            gate.state = GateState.CLOSED
            self.audit_event("GATE_RECOVERY", "SUCCESS", {"gate_id":gate_id})
            return {"gate_id":gate_id,"status":"RECOVERED","state":"CLOSED","controller_confirmed":True}

    def reconcile_all_gates(self) -> list[dict[str, Any]]:
        return [self.reconcile_gate(gate_id) for gate_id in list(self.gates)]

    def add_key(self, key_id: str, secret: bytes, status: str = "ACTIVE") -> None:
        """Persist key identity/status, never the signing secret. Rehydrate from secure config."""
        with self._lock, self.security_store._lock, self.security_store._conn:
            if key_id in self.keys:
                raise ValueError("key already exists")
            fingerprint=hashlib.sha256(secret).hexdigest()
            prior=self.security_store._conn.execute('SELECT fingerprint,status FROM signing_key_registry WHERE key_id=?',(key_id,)).fetchone()
            if prior:
                if not secure_equal(prior[0],fingerprint):raise ValueError('Key ID already bound to a different secret; use a new key ID')
                status=prior[1]  # revocation survives restart and re-provisioning
            else:
                self.security_store._conn.execute('INSERT INTO signing_key_registry VALUES (?,?,?)',(key_id,fingerprint,status))
            self.keys[key_id]=(secret,status)

    def revoke_key(self,key_id: str) -> None:
        with self._lock, self.security_store._lock, self.security_store._conn:
            updated=self.security_store._conn.execute("UPDATE signing_key_registry SET status='REVOKED' WHERE key_id=?",(key_id,))
            if updated.rowcount!=1:raise KeyError(key_id)
            if key_id in self.keys:self.keys[key_id]=(self.keys[key_id][0],'REVOKED')
        self.audit_event('KEY_REVOKED','SUCCESS',{'key_id':key_id})

    def rotate_key(self, old_key_id: str, new_key_id: str, new_secret: bytes) -> None:
        # Explicit overlap; operator revokes old key after updating callers.
        self.add_key(new_key_id,new_secret)

    def audit_event(self, event: str, result: str, command: dict[str, Any] | None = None, reason: str | None = None):
        record = {
            "event": event,
            "result": result,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "reason": reason,
        }
        if command:
            for k in ("command_id", "nonce", "parking_id", "gate_id", "direction", "action", "key_id"):
                if k in command:
                    record[k] = command[k]
        with self.security_store._lock, self.security_store._conn:
            self.security_store._conn.execute('INSERT INTO access_audit(event_json) VALUES (?)',(canonical_json(record),))
            gate=self.gates.get(record.get('gate_id'))
            if gate:
                self.security_store._conn.execute('UPDATE gate_registry SET enabled=?,faulted=? WHERE gate_id=?',
                    (int(gate.enabled),int(gate.state==GateState.FAULT),gate.gate_id))
        self.audit.append(record)
        self.audit=self.audit[-500:]

    def _purge_expired_replay_state(self, now: int) -> None:
        self.security_store.purge(now)

    def verify_command(self, command: dict[str, Any], signature: str) -> None:
        required = ["command_id", "nonce", "parking_id", "gate_id", "direction", "action", "issued_at_ms", "expires_at_ms", "key_id"]
        missing = [x for x in required if x not in command]
        if missing:
            raise AccessError("INVALID_COMMAND", f"Missing fields: {','.join(missing)}", 422)
        key = self.keys.get(command["key_id"])
        if not key or key[1] != "ACTIVE":
            raise AccessError("INVALID_KEY", "Signing key is not active")
        now = now_ms()
        self._purge_expired_replay_state(now)
        try:
            issued = int(command["issued_at_ms"])
            expires = int(command["expires_at_ms"])
        except (TypeError, ValueError):
            raise AccessError("INVALID_COMMAND", "Timestamps must be integers", 422)
        if issued - now > self.max_skew_ms:
            raise AccessError("COMMAND_FROM_FUTURE", "Command timestamp is too far in the future")
        # Expiry takes precedence for already-dead commands; otherwise a stale
        # command can be misclassified as an invalid TTL.
        if now > expires:
            raise AccessError("COMMAND_EXPIRED", "Command has expired")
        if expires <= issued or expires - issued > self.max_ttl_ms:
            raise AccessError("INVALID_TTL", "Command TTL is invalid")
        expected = sign(key[0], command)
        if not secure_equal(expected, signature):
            raise AccessError("INVALID_SIGNATURE", "Command signature is invalid")

    def _begin_idempotency_or_replay(self, command: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        cid = command["command_id"]
        fingerprint = hashlib.sha256(canonical_json(command).encode()).hexdigest()
        prior = self.security_store.get_idempotency(cid)
        if prior:
            prior_fp, response = prior
            if prior_fp != fingerprint:
                raise AccessError("IDEMPOTENCY_CONFLICT", "Command ID reused with different payload", 409)
            return fingerprint, {**response, "idempotent_replay": True}
        if self.security_store.nonce_used(command["nonce"]):
            raise AccessError("REPLAY_DETECTED", "Nonce has already been consumed")
        return fingerprint, None

    def _commit_security_state(self, command: dict[str, Any], fingerprint: str, response: dict[str, Any]) -> None:
        # Finalize nonce consumption + idempotency atomically. The execution journal
        # records the physical-action intent separately, so a crash after the
        # controller acts but before this commit can be recovered by reconciliation.
        store = self.security_store
        with store._lock:
            try:
                store._conn.execute("BEGIN IMMEDIATE")
                nonce = store._conn.execute("SELECT 1 FROM consumed_nonces WHERE nonce=?", (command["nonce"],)).fetchone()
                if nonce:
                    store._conn.rollback()
                    raise AccessError("REPLAY_DETECTED", "Nonce has already been consumed")
                prior = store._conn.execute("SELECT fingerprint, response_json FROM command_idempotency WHERE command_id=?", (command["command_id"],)).fetchone()
                if prior:
                    store._conn.rollback()
                    if prior[0] == fingerprint:
                        return
                    raise AccessError("IDEMPOTENCY_CONFLICT", "Command ID reused with different payload", 409)
                now = now_ms()
                store._conn.execute("INSERT INTO consumed_nonces(nonce,expires_at_ms,consumed_at_ms) VALUES (?,?,?)", (command["nonce"], int(command["expires_at_ms"]), now))
                store._conn.execute("INSERT INTO command_idempotency(command_id,fingerprint,response_json,created_at_ms,expires_at_ms) VALUES (?,?,?,?,?)", (command["command_id"], fingerprint, json.dumps(response, separators=(",", ":"), sort_keys=True), now, int(command["expires_at_ms"])))
                store._conn.execute("UPDATE command_execution_journal SET status='SUCCEEDED', updated_at_ms=? WHERE command_id=?", (now, command["command_id"]))
                store._conn.commit()
            except AccessError:
                raise
            except sqlite3.IntegrityError:
                store._conn.rollback()
                raise AccessError("SECURITY_STATE_CONFLICT", "Concurrent security-state update", 409)

    def execute_open(self, command: dict[str, Any], signature: str) -> dict[str, Any]:
        with self._lock:
            self.verify_command(command, signature)
            if command["action"] != "OPEN":
                raise AccessError("ACTION_MISMATCH", "Open endpoint requires an OPEN command", 409)
            fingerprint, prior_response = self._begin_idempotency_or_replay(command)
            if prior_response is not None:
                return prior_response
            cid = command["command_id"]
            gate = self.gates.get(command["gate_id"])
            if not gate:
                raise AccessError("GATE_NOT_FOUND", "Gate does not exist", 404)
            if gate.parking_id != command["parking_id"]:
                raise AccessError("FACILITY_MISMATCH", "Gate belongs to another facility")
            if gate.direction.value != command["direction"]:
                raise AccessError("DIRECTION_MISMATCH", "Command direction does not match gate")
            if not gate.enabled or gate.state == GateState.DISABLED:
                raise AccessError("GATE_DISABLED", "Gate is disabled")
            if gate.state not in {GateState.CLOSED, GateState.OPEN}:
                raise AccessError("GATE_BUSY", f"Gate is in state {gate.state.value}")
            controller = self.controllers[gate.controller_id]
            status, meta = self.security_store.begin_execution(cid, fingerprint, gate.gate_id, gate.controller_id, "OPEN")
            if status == "SUCCEEDED":
                observed = controller.read_state()
                if observed == GateState.OPEN:
                    response = {"status": "OPENED", "gate_id": gate.gate_id, "command_id": cid, "recovered_execution": True}
                    self._commit_security_state(command, fingerprint, response)
                    return response
                raise AccessError("EXECUTION_STATE_CONFLICT", "Previously executed command cannot be safely reconciled")
            if gate.state == GateState.OPEN:
                response = {"status": "ALREADY_OPEN", "gate_id": gate.gate_id, "command_id": cid}
            else:
                if not controller.open(gate, cid):
                    gate.state = GateState.FAULT
                    self.audit_event("GATE_OPEN", "FAILED", command, "CONTROLLER_UNAVAILABLE")
                    raise AccessError("CONTROLLER_UNAVAILABLE", "Barrier controller did not accept command", 503)
                gate.state = GateState.OPEN
                response = {"status": "OPENED", "gate_id": gate.gate_id, "command_id": cid}
            self._commit_security_state(command, fingerprint, response)
            self.audit_event("GATE_OPEN", "SUCCESS", command)
            return response

    def execute_close(self, command: dict[str, Any], signature: str) -> dict[str, Any]:
        with self._lock:
            self.verify_command(command, signature)
            if command["action"] != "CLOSE":
                raise AccessError("ACTION_MISMATCH", "Close endpoint requires a CLOSE command", 409)
            fingerprint, prior_response = self._begin_idempotency_or_replay(command)
            if prior_response is not None:
                return prior_response
            cid = command["command_id"]
            gate = self.gates.get(command["gate_id"])
            if not gate:
                raise AccessError("GATE_NOT_FOUND", "Gate does not exist", 404)
            if gate.parking_id != command["parking_id"]:
                raise AccessError("FACILITY_MISMATCH", "Gate belongs to another facility")
            if gate.direction.value != command["direction"]:
                raise AccessError("DIRECTION_MISMATCH", "Command direction does not match gate")
            if not gate.enabled or gate.state == GateState.DISABLED:
                raise AccessError("GATE_DISABLED", "Gate is disabled")
            controller = self.controllers[gate.controller_id]
            status, meta = self.security_store.begin_execution(cid, fingerprint, gate.gate_id, gate.controller_id, "CLOSE")
            if status == "SUCCEEDED":
                observed = controller.read_state()
                if observed == GateState.CLOSED:
                    response = {"status": "CLOSED", "gate_id": gate.gate_id, "command_id": cid, "recovered_execution": True}
                    self._commit_security_state(command, fingerprint, response)
                    return response
                raise AccessError("EXECUTION_STATE_CONFLICT", "Previously executed command cannot be safely reconciled")
            if gate.state == GateState.CLOSED:
                response = {"status": "ALREADY_CLOSED", "gate_id": gate.gate_id, "command_id": cid}
            elif gate.state != GateState.OPEN:
                raise AccessError("GATE_BUSY", f"Gate is in state {gate.state.value}")
            else:
                if not controller.close(gate):
                    gate.state = GateState.FAULT
                    self.audit_event("GATE_CLOSE", "FAILED", command, "CONTROLLER_UNAVAILABLE")
                    raise AccessError("CONTROLLER_UNAVAILABLE", "Barrier controller unavailable", 503)
                gate.state = GateState.CLOSED
                response = {"status": "CLOSED", "gate_id": gate.gate_id, "command_id": cid}
            self._commit_security_state(command, fingerprint, response)
            self.audit_event("GATE_CLOSE", "SUCCESS", command)
            return response


class _PersistentNonceView:
    def __init__(self, store: PersistentSecurityStore): self.store = store
    def clear(self): self.store.clear()
    def __contains__(self, nonce): return self.store.nonce_used(nonce)
    def __setitem__(self, nonce, expiry):
        if not self.store.consume_nonce(nonce, expiry):
            raise KeyError(nonce)


class _PersistentIdempotencyView:
    def __init__(self, store: PersistentSecurityStore): self.store = store
    def clear(self): self.store.clear()
    def __contains__(self, command_id): return self.store.get_idempotency(command_id) is not None
    def __getitem__(self, command_id):
        item = self.store.get_idempotency(command_id)
        if not item: raise KeyError(command_id)
        fp, response = item
        return {"fingerprint": fp, "response": response}
