# Physical Access-Control Module — v0.3

## Status
- Standalone implementation: PASS
- Persistence/replay/idempotency: PASS
- Restart/reconciliation safety: PASS
- Test suite: 44/44 passed
- API smoke test: PASS

## v0.3 additions
- Persistent mock-controller physical state.
- Controller state read/reconciliation.
- Startup reconciliation after seeded gate/controller registration.
- Fail-safe FAULT state on controller offline or sensor/physical disagreement.
- Admin reconciliation endpoint.
- Regression tests for restart, external OPEN state, sensor disagreement, offline controller, and synchronized state.

## Not frozen yet
Remaining adversarial work should target controller command/response failure windows, physical movement acknowledgement, concurrent OPEN/CLOSE races, key compromise/recovery, and audit durability.


### v0.4 — failure-window/idempotent physical execution hardening
- Persistent command execution journal with PENDING/SUCCEEDED state.
- Recovery after response-loss/crash window without duplicate physical actuation.
- Atomic nonce + idempotency finalization.
- Concurrent OPEN/CLOSE race regression coverage.
- Full suite: 42/42 passed.
