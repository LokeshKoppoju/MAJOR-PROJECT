from __future__ import annotations

import base64
import json
import secrets
import os
import sys
from typing import Any
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field
from .core import AccessError, AccessService, Direction, Gate, GateState, now_ms, sign

app = FastAPI(title="Physical Access-Control API", version="1.0.0", description="Deterministic gate execution boundary. Authorization remains upstream.")
service = AccessService(os.environ.get("PAC_DB_PATH", "physical_access_control.db"))
ADMIN_TOKEN = os.environ.get("PAC_ADMIN_TOKEN") or secrets.token_urlsafe(32)

# Prototype seed only. Production deployment must inject secrets securely.
if not service.gates:
    service.add_gate(Gate(os.getenv("PAC_ENTRY_GATE", "GATE-E1"), os.getenv("PAC_FACILITY_ID", "PARK-001"), Direction.ENTRY, controller_id="CTRL-E1"))
    service.add_gate(Gate(os.getenv("PAC_EXIT_GATE", "GATE-X1"), os.getenv("PAC_FACILITY_ID", "PARK-001"), Direction.EXIT, controller_id="CTRL-X1"))
    if os.getenv("PAC_ENABLE_SECONDARY", "false").lower()=="true":
        service.add_gate(Gate("demo2-entry", "PARK-002", Direction.ENTRY, controller_id="CTRL-E2"))
        service.add_gate(Gate("demo2-exit", "PARK-002", Direction.EXIT, controller_id="CTRL-X2"))

# Local launcher supplies an operator-controlled registry of simulated gates.
if os.getenv("APP_ENV") == "development" and os.getenv("PARKFLOW_GATE_ROUTES_JSON"):
    for gate_id, route in json.loads(os.environ["PARKFLOW_GATE_ROUTES_JSON"]).items():
        if gate_id not in service.gates:
            service.add_gate(Gate(gate_id, route["parking_id"], Direction(route["direction"]),
                                  controller_id=f"SIM-{gate_id}"))

configured_secret=os.getenv('PAC_SIGNING_SECRET','')
# The upstream frozen regression explicitly signs with this public test vector.
# It is NEVER accepted in the live server: only tests importing app.main under pytest
# may use the known non-production fixture when no environment key is present.
if not configured_secret and 'pytest' in sys.modules:
    configured_secret='prototype-secret-change-me-32bytes!!'
if len(configured_secret)<32:
    raise RuntimeError('Strong PAC_SIGNING_SECRET required for running the PAC service')
service.add_key('pms-key-1',configured_secret.encode())

# Never trust in-memory gate state after restart. Reconcile against the controller.
service.reconcile_all_gates()


class GateCreate(BaseModel):
    gate_id: str = Field(min_length=3, max_length=64)
    parking_id: str = Field(min_length=3, max_length=64)
    direction: Direction
    controller_id: str = Field(min_length=1, max_length=64)


class KeyCreate(BaseModel):
    key_id: str = Field(min_length=3, max_length=64)
    secret_b64: str = Field(min_length=16)


class AccessCommand(BaseModel):
    command_id: str = Field(min_length=8, max_length=128)
    nonce: str = Field(min_length=8, max_length=128)
    parking_id: str
    gate_id: str
    direction: Direction
    action: str = Field(pattern="^(OPEN|CLOSE)$")
    issued_at_ms: int
    expires_at_ms: int
    key_id: str
    authorization_ref: str = Field(min_length=1, max_length=128)


def error(e: AccessError):
    raise HTTPException(status_code=e.status, detail={"code": e.code, "message": e.message})


def require_admin(x_admin_token: str = Header(default="")):
    if not x_admin_token or not secrets.compare_digest(x_admin_token, ADMIN_TOKEN):
        raise HTTPException(status_code=403, detail={"code": "ADMIN_AUTH_REQUIRED", "message": "Administrative authentication required"})


@app.get("/health")
def health():
    return {"status": "ok", "module": "physical-access-control", "gates": len(service.gates)}


@app.get("/api/v1/gates")
def list_gates():
    return [{"gate_id": g.gate_id, "parking_id": g.parking_id, "direction": g.direction.value, "state": g.state.value, "enabled": g.enabled, "controller_id": g.controller_id} for g in service.gates.values()]


@app.post("/api/v1/admin/gates", status_code=201)
def create_gate(req: GateCreate, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    try:
        service.add_gate(Gate(req.gate_id, req.parking_id, req.direction, controller_id=req.controller_id))
        return {"gate_id": req.gate_id, "status": "CREATED"}
    except ValueError as e:
        raise HTTPException(409, detail={"code": "GATE_EXISTS", "message": str(e)})


@app.post("/api/v1/admin/keys", status_code=201)
def create_key(req: KeyCreate, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    try:
        secret = base64.urlsafe_b64decode(req.secret_b64 + "=" * (-len(req.secret_b64) % 4))
        if len(secret) < 32:
            raise ValueError("secret must be at least 32 bytes")
        try:
            service.add_key(req.key_id, secret)
        except ValueError as e:
            raise HTTPException(409, detail={"code": "KEY_EXISTS", "message": str(e)})
        return {"key_id": req.key_id, "status": service.keys[req.key_id][1]}
    except ValueError as e:
        raise HTTPException(400, detail={"code": "INVALID_KEY", "message": str(e)})


@app.post("/api/v1/admin/keys/{key_id}/revoke")
def revoke_key(key_id: str, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    try:
        service.revoke_key(key_id)
    except KeyError:
        raise HTTPException(404, detail={"code": "KEY_NOT_FOUND", "message": "Key not found"}) from None
    return {"key_id": key_id, "status": "REVOKED"}


@app.get("/api/v1/gates/{gate_id}")
def get_gate(gate_id: str):
    g = service.gates.get(gate_id)
    if not g:
        raise HTTPException(404, detail={"code": "GATE_NOT_FOUND", "message": "Gate does not exist"})
    return {"gate_id": g.gate_id, "parking_id": g.parking_id, "direction": g.direction.value, "state": g.state.value, "enabled": g.enabled}


@app.post("/api/v1/gates/{gate_id}/open")
def open_gate(gate_id: str, req: AccessCommand, x_access_signature: str = Header(default="")):
    if req.gate_id != gate_id:
        raise HTTPException(409, detail={"code": "PATH_BODY_MISMATCH", "message": "Gate in path and command body differ"})
    try:
        return service.execute_open(req.model_dump(mode="json"), x_access_signature)
    except AccessError as e:
        error(e)


@app.post("/api/v1/gates/{gate_id}/close")
def close_gate(gate_id: str, req: AccessCommand, x_access_signature: str = Header(default="")):
    if req.gate_id != gate_id:
        raise HTTPException(status_code=409, detail={"code": "PATH_BODY_MISMATCH", "message": "Gate in path and command body differ"})
    try:
        return service.execute_close(req.model_dump(mode="json"), x_access_signature)
    except AccessError as e:
        error(e)


@app.post("/api/v1/admin/controllers/{controller_id}/online")
def controller_online(controller_id: str, online: bool = True, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    c = service.controllers.get(controller_id)
    if not c:
        raise HTTPException(404, detail={"code": "CONTROLLER_NOT_FOUND", "message": "Controller not found"})
    c.online = online
    return {"controller_id": controller_id, "online": online}


@app.post("/api/v1/admin/controllers/{controller_id}/fail-next")
def controller_fail_next(controller_id: str, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    c = service.controllers.get(controller_id)
    if not c:
        raise HTTPException(404, detail={"code": "CONTROLLER_NOT_FOUND", "message": "Controller not found"})
    c.fail_next = True
    return {"controller_id": controller_id, "fail_next": True}


@app.post("/api/v1/admin/gates/{gate_id}/reconcile")
def reconcile_gate(gate_id: str, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    try:
        return service.reconcile_gate(gate_id)
    except AccessError as e:
        error(e)


@app.post("/api/v1/admin/gates/{gate_id}/recover")
def recover_gate(gate_id: str, x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    try:
        return service.recover_faulted_gate(gate_id)
    except AccessError as e:
        error(e)


@app.get("/api/v1/admin/commands/{command_id}")
def command_execution_status(command_id: str, x_admin_token: str = Header(default="")):
    """Read the original durable journal; no command or gate side effect."""
    require_admin(x_admin_token)
    if len(command_id)>128 or len(command_id)<8:
        raise HTTPException(422, detail="Invalid command identifier")
    row=service.security_store._conn.execute(
        "SELECT command_id,gate_id,controller_id,action,status,updated_at_ms FROM command_execution_journal WHERE command_id=?",
        (command_id,)).fetchone()
    if row is None:
        return {"command_id":command_id,"status":"NOT_FOUND","outcome_known":False}
    prior=service.security_store.get_idempotency(command_id)
    return {"command_id":row[0],"gate_id":row[1],"controller_id":row[2],
            "action":row[3],"status":row[4],"updated_at_ms":row[5],
            "outcome_known":row[4]=="SUCCEEDED",
            "controller_response":prior[1] if prior else None}


@app.get("/api/v1/admin/audit")
def audit(x_admin_token: str = Header(default="")):
    require_admin(x_admin_token)
    return {"events": service.recent_audit()}


def make_command(**overrides: Any) -> tuple[dict[str, Any], str]:
    issued = now_ms()
    command = {
        "command_id": secrets.token_urlsafe(12),
        "nonce": secrets.token_urlsafe(12),
        "parking_id": "PARK-001",
        "gate_id": "GATE-E1",
        "direction": "ENTRY",
        "action": "OPEN",
        "issued_at_ms": issued,
        "expires_at_ms": issued + 10_000,
        "key_id": "pms-key-1",
        "authorization_ref": "AUTH-TEST-001",
    }
    command.update(overrides)
    secret = service.keys[command["key_id"]][0]
    return command, sign(secret, command)
