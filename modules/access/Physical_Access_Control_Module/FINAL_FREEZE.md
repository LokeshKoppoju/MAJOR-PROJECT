# Physical Access-Control Module — Final Freeze

## Status

**FROZEN — standalone Module 3**

## Validation

- Full regression suite: **42/42 passed**
- Failures: **0**
- Scope: standalone physical access-control boundary with mock controller

## Included security and safety coverage

- Authenticated command verification
- Facility and gate binding
- Timestamp / TTL validation
- Replay protection with persistent nonce state
- Command idempotency
- Persistent execution journal
- Restart-safe recovery
- Controller state reconciliation
- Unknown/mismatched physical state -> FAULT
- Controller offline/failure handling
- Concurrent OPEN/CLOSE serialization
- Lost-response recovery without duplicate actuation
- Key rotation and revocation boundaries
- Auditability
- Malformed/expired/future command rejection

## Architectural boundary

The module executes authenticated access commands; it does **not** decide parking authorization. The PMS remains the authority that issues the authorization.

## Explicit prototype boundary

The barrier controller is mocked. Real motor/controller hardware, production networking, and physical sensor hardware are outside this standalone module and belong to the later integration/deployment phase.

## Freeze rule

No further feature/version changes are made to Module 3 during standalone development. Any integration-specific changes must be handled in the integration phase and must not silently alter this frozen baseline.
