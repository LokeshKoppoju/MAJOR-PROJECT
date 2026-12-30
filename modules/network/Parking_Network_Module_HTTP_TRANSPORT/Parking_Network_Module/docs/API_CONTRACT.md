# Parking Network API v1 Contract

Base path: `/api/v1`  
Transport: HTTPS in deployment  
Representation: JSON  
Datetime format: ISO 8601 with an explicit UTC offset  
Interactive contract: `/openapi.json` and `/docs`

## Core endpoint map

| Method | Endpoint | Auth | Purpose |
|---|---|---|---|
| `GET` | `/vehicle-types` | Public | Active extensible vehicle taxonomy |
| `GET` | `/features` | Public | Active extensible facility-feature taxonomy |
| `POST` | `/admin/operators` | Admin | Create operator and issue one-time token |
| `POST` | `/admin/vehicle-types` | Admin | Add a vehicle type |
| `POST` | `/admin/features` | Admin | Add a feature |
| `PATCH` | `/admin/vehicle-types/{code}` | Admin | Activate/deactivate a vehicle type |
| `PATCH` | `/admin/features/{code}` | Admin | Activate/deactivate a feature |
| `GET` | `/admin/facilities?registration_status=...` | Admin | Review the facility registry by status |
| `GET` | `/admin/facilities/{parking_id}/health-records` | Admin | Inspect persisted health-check history |
| `POST` | `/admin/facilities/{parking_id}/review/reject` | Admin | Reject a possible duplicate after review |
| `GET` | `/admin/audit-events` | Admin | Read redacted audit history |
| `GET` | `/admin/audit-events/verify` | Admin | Verify application audit hash chain |
| `POST` | `/operator/facilities` | Operator | Register a facility as pending |
| `GET` | `/operator/facilities` | Operator | List only the caller's facilities |
| `GET` | `/operator/facilities/{parking_id}` | Operator | Read a managed facility |
| `PATCH` | `/operator/facilities/{parking_id}` | Operator | Update allowed metadata; some edits require re-verification |
| `GET` | `/operator/facilities/{parking_id}/operating-hours` | Operator | Read recurring operating-hours windows |
| `PUT` | `/operator/facilities/{parking_id}/operating-hours` | Operator | Replace the recurring weekly schedule |
| `GET` | `/operator/facilities/{parking_id}/closures` | Operator | List temporary closures |
| `POST` | `/operator/facilities/{parking_id}/closures` | Operator | Add a temporary closure |
| `DELETE` | `/operator/facilities/{parking_id}/closures/{closure_id}` | Operator | Remove a closure owned by the facility operator |
| `POST` | `/operator/facilities/{parking_id}/verification` | Operator | Verify against the injected adapter (currently mock-only) |
| `POST` | `/operator/facilities/{parking_id}/credential-rotations` | Operator | Issue a new machine secret once, preserving old credential overlap |
| `POST` | `/operator/facilities/{parking_id}/credential-rotations/{credential_id}/finalize` | Operator | Revoke prior active credentials after cutover |
| `POST` | `/admin/facilities/{parking_id}/review/approve` | Admin | Approve a possible duplicate for operator verification |
| `POST` | `/admin/facilities/{parking_id}/suspensions` | Admin | Suspend and remove from normal discovery |
| `DELETE` | `/admin/facilities/{parking_id}/suspension` | Admin | Return facility to pending verification |
| `PUT` | `/admin/dev/mock-pms/{parking_id}` | Admin, development only | Configure mock PMS failure/availability profile |
| `GET` | `/facilities/{parking_id}` | Public | Read an active discoverable facility |
| `POST` | `/discovery/search` | Public, rate limited | Search and create short-lived search context |
| `GET` | `/discovery/searches/{search_id}?cursor=...` | Public, rate limited | Retrieve next page and re-query its PMS observations |

`GET /health` is outside the versioned base path.

Hold/confirm/cancel forwarding is intentionally not exposed yet: it must use the real platform's authenticated user-principal contract and a real PMS adapter. A client-supplied user ID is not an acceptable substitute for authentication.

## Discovery request

```json
{
  "origin": { "latitude": 17.44, "longitude": 78.35 },
  "radius": {
    "mode": "FLEXIBLE",
    "preferred_radius_km": 3,
    "max_radius_km": 5
  },
  "vehicle": { "type_code": "SUV" },
  "required_features": ["EV_CHARGING", "COVERED"],
  "parking_interval": {
    "starts_at": "2026-10-22T18:00:00+05:30",
    "ends_at": "2026-10-22T20:00:00+05:30"
  },
  "minimum_results": 3,
  "page_size": 10
}
```

Validation rules:

- Coordinates must be within valid latitude/longitude ranges.
- The requested interval must use timezone-aware timestamps, be ordered, and be no longer than seven days.
- `vehicle.type_code` and all `required_features` must be registered active taxonomy entries.
- `STRICT` forces `max_radius_km` to match `preferred_radius_km`; a larger maximum is rejected.
- `FLEXIBLE` may expand in one-kilometre tiers up to the explicit maximum, but stops once `minimum_results` available results exist or the maximum is reached.
- Server-wide maximum radius, page size, candidate count, concurrency, per-facility timeout, global deadline and request rate limits cannot be overridden by the client.
- Vehicle-feature capability constraints are hard constraints: unknown or temporarily unavailable capability does not qualify as a match.
- Facilities outside their operating schedule or within a registered temporary closure are excluded for the requested interval.

## Discovery response semantics

Each result includes facility identity/metadata, measured straight-line distance, current feature status, availability, price estimate and whether it is outside the preferred radius.

Availability statuses:

- `AVAILABLE`: PMS responded with a positive count and observation is within its freshness window.
- `FULL`: PMS responded with zero available slots and observation is still sufficiently fresh.
- `UNKNOWN`: data is too old or cannot safely be interpreted as current.
- `UNREACHABLE`: the latest discovery attempt could not reach the PMS before bounded retry/deadline.

`UNREACHABLE` is not the same as `FULL`. Old slot counts and prices are omitted once the observation exceeds `AVAILABILITY_UNKNOWN_SECONDS`. `checked_at` is the timestamp supplied by the PMS (normalized to UTC in this prototype) and `freshness` is calculated by the Network.

The price estimate uses integer minor units (`INR 100.00` is `10000`). It is informational only and is not a price guarantee. A real hold endpoint must have the PMS recalculate the price and require explicit user confirmation if it materially changes.

`next_cursor` is an opaque HMAC-signed cursor bound to a search ID, offset and expiry. It must not be edited by a client. Search contexts expire after `SEARCH_CONTEXT_TTL_SECONDS`. Ordering remains stable within the context; availability and price are queried afresh for page requests.

## Facility registration

Registration must be performed by an authenticated operator. `parking_id` is generated by the Network and cannot be supplied by the caller. Vehicle type and feature codes must already exist in the active taxonomy.

Operating hours define every weekday (Monday `0` through Sunday `6`). An open interval with equal opening and closing times represents a 24-hour window; `closes_at < opens_at` denotes an overnight window. Facility timezone is an IANA timezone name.

`api_base_url` must use HTTPS, must not embed credentials, and rejects local/private literal targets. This code does not fetch the endpoint; real outbound verification must additionally enforce DNS-resolved IP checks, safe redirects, egress restrictions and endpoint ownership proof.

Registration creates `PENDING` or `PENDING_REVIEW`. Only a verified `ACTIVE` facility is normally discoverable. The current verification route is explicitly backed by `MockPMSAdapter` and must not be mistaken for proof of a real service endpoint.

## Error envelope

```json
{
  "error": {
    "code": "FACILITY_NOT_FOUND",
    "message": "Facility not found.",
    "details": [],
    "retryable": false
  },
  "request_id": "req_a1b2c3"
}
```

Common statuses: `400` invalid cursor, `401` missing/invalid auth, `403` forbidden, `404` not found/undisclosed, `409` conflict, `410` expired search context, `422` schema/semantic validation, `429` rate limited, `502` invalid upstream response, `503` Network unavailable, `504` deadline exceeded. Per-facility failures normally yield `200` with partial results and warnings instead of failing the whole discovery search.

## Facility machine HMAC canonicalization

The signing helper uses these newline-separated fields, in this exact order:

```text
<timestamp>
<request_id>
<UPPERCASE HTTP method>
<normalized path>
<lowercase hex SHA-256 of exact request body bytes>
```

The signature is lowercase hexadecimal HMAC-SHA256. The HTTP adapter still needs to add timestamp skew enforcement, nonce/request-ID replay storage, credential-to-facility scoping, and a real signed transport before production integration.

## Idempotency and booking boundary

The Network must preserve idempotency keys for future state-changing proxy operations, but must not persist booking state as its own source of truth. The PMS response remains authoritative. Booking proxy endpoints are not implemented in this slice because the platform principal contract is not yet connected.
