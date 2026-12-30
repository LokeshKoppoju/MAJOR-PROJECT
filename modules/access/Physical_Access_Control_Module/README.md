# Physical Access-Control Module

Standalone deterministic gate-execution boundary for the Smart Parking system.

## Run
```bash
pip install -r requirements.txt
set PAC_ADMIN_TOKEN=<strong-token>
uvicorn app.main:app --host 127.0.0.1 --port 8020
```
Swagger: `http://127.0.0.1:8020/docs`

## Safety boundary
The module executes authenticated PMS access commands. It does not decide parking authorization.

Security properties include HMAC verification, timestamp/TTL validation, persistent nonce replay protection, persistent command idempotency, facility/gate/direction binding, admin authentication, controller failure handling, and restart reconciliation.

After restart the service reconciles in-memory gate state against the controller observation. Any mismatch, unavailable controller, or sensor disagreement fails closed by moving the gate to `FAULT` rather than assuming `CLOSED`.
