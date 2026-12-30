# Module 2 implementation status

## Delivered in this increment

- Standalone FastAPI service for the Parking Network, configured to run on port `8010`.
- SQLAlchemy Network registry schema with extensible vehicle types and feature taxonomy.
- Operator token authentication, independent facility credentials, encrypted credential storage, overlap-based machine-credential rotation and HMAC signing helpers.
- Facility registration, duplicate review flow, registry metadata updates, verification through an injected mock adapter, suspension/reactivation, health history, schedule management and temporary closure management.
- Strict and flexible radius discovery, active taxonomy validation, feature constraints, operating-hour/closure filtering, bounded parallel mock-PMS queries, partial-failure behavior, freshness handling, stable short-lived pagination and signed cursors.
- Shared error envelope, request IDs, in-process rate limits, append-only application audit records with hash-chain verification.
- Runtime-generated OpenAPI contract at `docs/openapi.v1.json`.
- **39 tests passing** with the included test configuration.

## Verified commands

```powershell
python -m compileall -q app scripts tests
pytest -q
python -m scripts.export_openapi
uvicorn app.main:app --reload --port 8010
```

Expected current test result: `39 passed`.

## Explicitly not complete

This is an independently testable research prototype, not a production-ready or integrated multi-facility service.

1. The PMS adapter is a deterministic mock. The application does not send outbound calls to `api_base_url` yet.
2. HMAC canonical-signing helpers exist, but live HTTP integration, DNS-resolved SSRF defense, redirect restrictions, replay/nonce storage and egress enforcement are not connected.
3. Booking/hold/confirm/cancel forwarding is intentionally absent until the real platform authentication-principal and PMS idempotency contracts are agreed.
4. Rate limiting uses process memory; production deployment needs a shared store or gateway.
5. SQLAlchemy creates tables automatically; Alembic migrations, production secret-management/KMS and external tamper-evident audit anchoring are not included.
6. The audit hash chain can detect many edits/reordering but cannot prevent a privileged database administrator from rewriting the tail without external anchoring.

The frozen PMS source was not modified by this work. Network/PMS integration remains a separate future phase after this module is independently tested and frozen.
