# Parking Network / Discovery Layer — Module 2

**Status:** runnable prototype baseline, isolated from the frozen Parking Management System (PMS).  
**API:** FastAPI + Pydantic v2 + SQLAlchemy 2.x.  
**Default port:** `8010` (kept separate from the PMS's typical local port `8000`).

The Parking Network is the registry, discovery, aggregation and routing boundary between a user-facing client/AI layer and multiple independently operated parking facilities.

> **Authority boundary:** the Network is not the authoritative owner of slots, reservations, holds, parking sessions, QR credentials, payments, vehicle ownership, occupancy or barrier authorization. Facility/PMS state must decide any actual booking or access action.

## Implemented in this increment

- Extensible relational catalogs for vehicle types and facility features; adding a type such as `TRACTOR` does not require a schema change. Administrators can deactivate/reactivate taxonomy entries without deleting historical relationships.
- Operator identity separated from facility identity.
- One-time operator API tokens: only SHA-256 token hashes are stored.
- Facility registration, duplicate screening, admin review queue/reject/approve, mock verification, metadata updates, suspension/reactivation, health-history inspection and discoverability checks.
- Recurring, timezone-aware operating hours including overnight hours; operators can read/replace schedules, and temporary closure records can be listed/created/deleted and are respected by discovery.
- Independent facility machine-credential records, encrypted at rest with a local Fernet key, and overlap-based rotation/finalization.
- HMAC signing/verification primitives for canonical machine-to-machine requests.
- Discovery filtering by vehicle type, required feature, time interval, geography, strict radius and progressive flexible radius.
- Parallel PMS queries, per-query deadlines, one bounded retry for transient failures, bounded concurrency, a global search deadline and partial results.
- Explicit distinction between `FULL`, `UNKNOWN` and `UNREACHABLE`.
- Freshness handling: current observations are labeled `FRESH` or `AGING`; observations older than the configured unknown threshold are returned as `UNKNOWN` without a stale slot count or price.
- Signed cursor pagination. Candidate order is fixed for a short-lived search context; later pages re-query PMS data rather than freezing availability.
- Per-IP and per-client rate limiting for API traffic.
- Request/correlation IDs and an append-only application audit table with a hash chain and an admin verification endpoint.
- A deterministic mock PMS adapter for local development and exhaustive failure-path testing.
- **39 passing tests** in the current test suite at the current baseline (run `pytest -q`).

## Deliberate prototype boundary

This is the first runnable Network implementation, not a claim of production readiness:

1. **PMS transport is mocked.** The application makes no outbound requests to a facility's `api_base_url`. The verification endpoint verifies against the mock adapter, not actual endpoint ownership or a deployed PMS. That is intentional for independent module testing.
2. **Real signed HTTP integration is not wired yet.** HMAC canonical-signing helpers and encrypted machine-credential records are present; the real HTTP adapter, timestamp/nonce replay store, safe DNS resolution, redirect handling and egress controls are the next integration step.
3. **Booking forwarding is not implemented in this increment.** Hold/confirm/cancel routing should be added once the platform's authenticated user-principal contract is available. We must not invent a user identity mechanism inside the Network or let the Network own reservations.
4. Rate limiting is in-process memory. For multiple workers or production deployment, replace it with Redis/API-gateway enforcement.
5. SQLAlchemy creates tables on startup; Alembic migrations are not yet included. The hash-chain verification detects many in-table edits/reordering, but production tamper evidence also needs a separately anchored append-only/WORM log.
6. Endpoint syntax and literal private/loopback IPs are validated, but DNS rebinding/redirect/egress validation must be enforced by the real outbound adapter before any external call is enabled.
7. This is a research prototype. Do not expose the development server to the public internet.

## Architecture

```text
User Application / AI Supervisor
              |
              v
     Parking Network API
       |      |      |
       |      |      +---- Taxonomy / operator / audit
       |      +----------- Facility registry / search contexts
       +------------------ Bounded PMS adapter interface
                    |
           +--------+--------+
           v        v        v
         PMS A    PMS B    PMS C
           |        |        |
       own DB   own DB    own DB
```

The Network database intentionally excludes operational PMS tables such as slots, reservations, holds, sessions, payments, vehicle ownership, QR credentials and barrier state.

## Run locally — Windows PowerShell

From the folder containing this README:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` and replace `NETWORK_ADMIN_TOKEN` and `NETWORK_CURSOR_SIGNING_KEY` before sharing the service. For local work, the development defaults are accepted; they are intentionally rejected for `APP_ENV=production`. If `NETWORK_ENCRYPTION_KEY` is blank in development, the app creates `runtime_data/network/fernet.key` locally. Do not delete that key while retaining credential rows.

Seed the extensible taxonomies, one demo operator and three mock demonstration facilities:

```powershell
python -m scripts.seed_demo
```

On first run, the script prints the demo operator token **once**. Save it; the database stores only its hash. If the operator already exists, the token is not printed again.

Start the Network on a port distinct from the PMS:

```powershell
uvicorn app.main:app --reload --port 8010
```

Open:

- Swagger UI: <http://127.0.0.1:8010/docs>
- OpenAPI JSON: <http://127.0.0.1:8010/openapi.json>
- Health: <http://127.0.0.1:8010/health>

## Quick discovery walkthrough

1. Run the seed command and save the operator token.
2. Start the app on port `8010`.
3. Use one of the seeded demo facilities (each is explicitly a mock-backed fixture).
4. Send `POST /api/v1/discovery/search` with a timezone-aware interval, `vehicle.type_code`, required features, and a `radius` policy. The taxonomy endpoints `/api/v1/vehicle-types` and `/api/v1/features` expose the active codes.
5. Set `radius.mode` to `STRICT` to enforce the preferred radius exactly. Set it to `FLEXIBLE` with `max_radius_km` greater than the preferred radius to progressively expand the search when fewer than `minimum_results` available healthy matches are found.
6. To test failure isolation, use the development-only admin route `PUT /api/v1/admin/dev/mock-pms/{parking_id}` with `Authorization: Bearer <NETWORK_ADMIN_TOKEN>` to make one facility slow, unavailable, malformed or authentication-failing. The route is disabled when `APP_ENV=production`.

Sample search body (use future timestamps):

```json
{
  "origin": { "latitude": 17.44, "longitude": 78.35 },
  "radius": { "mode": "FLEXIBLE", "preferred_radius_km": 3, "max_radius_km": 5 },
  "vehicle": { "type_code": "CAR" },
  "required_features": ["COVERED"],
  "parking_interval": {
    "starts_at": "2026-10-22T18:00:00+05:30",
    "ends_at": "2026-10-22T20:00:00+05:30"
  },
  "minimum_results": 3,
  "page_size": 10
}
```

A discovery result is not a booking promise. A real PMS must revalidate availability and price when a hold is requested.

## Authentication

- Admin operations use `Authorization: Bearer $NETWORK_ADMIN_TOKEN`.
- Create operator credentials through `POST /api/v1/admin/operators`; the returned operator token is shown only once.
- Operator facility routes require that operator's bearer token. The operator ID is derived from the credential, not trusted from a request header.
- Machine credential rotation returns a new random secret once and stores the encrypted value. Both old and new facility credentials can remain active temporarily; finalize the rotation only after the PMS has been configured to use the new secret.
- The real PMS transport must sign requests with HMAC using the canonical request fields documented in `docs/API_CONTRACT.md`, and it must reject stale timestamps and replayed request IDs/nonces.

## Tests

```powershell
python -m compileall -q app scripts tests
pytest -q
```

The suite covers taxonomy extensibility, authentication/tenant isolation, endpoint validation, registration/verification, strict/flexible radii, hard capability constraints, partial failures, stale data, per-facility timeouts, signed cursors, pagination refresh, duplicate screening, suspension, schedules/closures, rate limiting, credential rotation/encryption and HMAC signatures.

## Implementation boundaries

See [`IMPLEMENTATION_STATUS.md`](IMPLEMENTATION_STATUS.md) for the delivered scope, verified commands, and explicit remaining work before production or real PMS integration.

## Project files

```text
Parking_Network_Module/
├── app/
│   ├── adapters.py          # Injected mock PMS adapter and failure simulator
│   ├── config.py            # Environment settings and startup guardrails
│   ├── database.py          # SQLAlchemy engine/session/schema
│   ├── main.py              # FastAPI routes and discovery orchestration
│   ├── models.py            # Network-owned relational schema
│   ├── network_service.py   # Geospatial math, hours, cursor signing
│   ├── schemas.py           # Strict Pydantic v2 request/response models
│   └── security.py          # Token hashing, encrypted secrets, HMAC, audit chain
├── docs/
│   ├── API_CONTRACT.md
│   ├── ARCHITECTURE.md
│   └── openapi.v1.json
├── scripts/seed_demo.py
├── scripts/export_openapi.py
├── tests/
├── .env.example
├── requirements.txt
└── README.md
```
