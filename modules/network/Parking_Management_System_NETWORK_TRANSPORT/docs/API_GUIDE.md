# API Guide

Interactive OpenAPI docs are available at `/docs` when the service runs locally. Unless stated otherwise, customer endpoints require `Authorization: Bearer <JWT>`. Staff endpoints require a token with role `STAFF` or `ADMIN`. Access-controller endpoints require `X-Device-Token` for a registered gate (or the shared development token for an unregistered demo gate in non-production environments).

## System and facility

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Service health and current adapter modes |
| `GET` | `/facility` | Read local facility configuration |
| `PATCH` | `/facility` | Staff/admin update facility, time zone, operating hours, status and base price |
| `GET` | `/slots` | Slot inventory with stable operational status |
| `POST` | `/slots` | Staff/admin add a slot |
| `PATCH` | `/slots/{slot_code}` | Staff/admin update slot features/status/configuration |
| `GET` | `/availability` | Query available slots for a time interval, vehicle type and required features |

## Vehicle, reservation and payment prototype

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/vehicles` | Register a vehicle and plate for the authenticated customer |
| `GET` | `/vehicles` | List the caller's active vehicles |
| `POST` | `/reservations/hold` | Atomically hold a compatible slot/time interval for 5 minutes |
| `POST` | `/reservations/{reservation_id}/payment` | Simulated payment attempt; confirms booking and issues QR once on success |
| `GET` | `/reservations` | List caller's reservations; staff can inspect the facility's reservations |
| `GET` | `/reservations/{reservation_id}` | Reservation/session status and details |
| `GET` | `/reservations/{reservation_id}/assignments` | Slot reassignment history |
| `GET` | `/notifications` | Caller notifications |
| `POST` | `/notifications/{notification_id}/read` | Mark own notification read |

All reservation timestamps must be timezone-aware. Price is estimated from the configured slot/facility hourly rate using hour-ceiling billing (minimum one chargeable hour for a positive duration). The booking payment is mocked locally.

## QR gate access

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/access/entry` | Authenticated registered plate text and QR validation |
| `POST` | `/access/exit` | Authenticated registered plate text and QR validation |

JSON access request:

```json
{
  "qr_token": "the-one-time-token-from-successful-payment",
  "observed_plate": "TS09AB1234",
  "gate_id": "ENTRY-1"
}
```

For image endpoints use multipart form fields `qr_token`, `gate_id`, and `image` (the image file), plus the gate's `X-Device-Token` header. Each gate credential is restricted to its configured direction.

## Staff operations

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/staff/gates` | Register an entry/exit/bidirectional gate; raw token returned once |
| `GET` | `/staff/gates` | List gates without returning credentials |
| `PATCH` | `/staff/gates/{gate_id}` | Enable/disable gate or change its direction |
| `POST` | `/staff/gates/{gate_id}/rotate-token` | Rotate gate credential; invalidates old token |
| `POST` | `/staff/access-fallback` | Identity-attested staff access when a customer cannot show QR |
| `POST` | `/staff/manual-bookings` | Create a staff-only paid (mock) walk-in/manual booking |
| `GET` | `/staff/alerts` | List open/resolved operational alerts |
| `POST` | `/staff/alerts/{alert_id}/resolve` | Record staff resolution details for an operational alert |
| `GET` | `/staff/gate-commands` | Inspect queued, acknowledged or failed gate commands |
| `GET` | `/staff/payments` | Inspect prototype payment ledger entries |
| `POST` | `/staff/reassignments/{reservation_id}/assign` | Manually assign a compatible available slot for a pending reassignment |
| `POST` | `/staff/gate-commands/{command_id}/retry` | Retry a failed entry command; exits require full revalidation through staff fallback |
| `POST` | `/staff/process-events` | Run a maintenance pass immediately |
| `GET` | `/staff/audit-logs` | Inspect operational audit records |
| `GET` | `/staff/metrics` | Counts of slot/reservation/session states and open/failed items |
| `POST` | `/dev/token` | Development-only token issuer; hidden (404) if disabled/production |

## Complete local walkthrough

1. `POST /dev/token` body `{"subject":"staff-1","role":"STAFF"}`. Use its response as a Bearer token in Swagger.
2. `POST /slots` body `{"slot_code":"A01","floor":"G","zone":"A","vehicle_type":"CAR","features":["COVERED"],"price_per_hour":40}`. Or run `python -m scripts.seed_demo` for sample slots.
3. Get a customer token: `POST /dev/token` body `{"subject":"customer-1","role":"CUSTOMER"}`.
4. `POST /vehicles` body `{"plate_number":"TS09AB1234","vehicle_type":"CAR"}` and save `vehicle_id`.
5. Select a future `start_at`/`end_at` with explicit offset (e.g. `+05:30`) and call `GET /availability` to verify the interval.
6. `POST /reservations/hold` with `vehicle_id`, `slot_code`, `start_at`, `end_at`.
7. `POST /reservations/{reservation_id}/payment`. If it returns `payment_status: SUCCEEDED`, save `qr_token` securely; it cannot be read again from the API.
8. Run `POST /access/entry` with the token, correct registered plate and `gate_id` (development shared token in `X-Device-Token` for an unregistered demo gate). It should return `barrier_opened: true` in simulator mode and `session_status: ACTIVE`.
9. `POST /access/exit` with the same token, plate and an exit gate ID. It calculates actual usage and returns closed status if the mock gate acknowledges.
10. Repeat entry/exit to verify replay is rejected. Inspect `/reservations`, `/notifications`, `/staff/audit-logs` and `/staff/metrics`.

### Expected access behavior

- Wrong plate → denied.
- Unknown/replayed QR → denied or reports already-entered without opening the barrier again.
- Booking before entry window or after deadline → denied.
- Two requests racing for a conflicting interval → at most one hold succeeds.
- New vehicle reaches a slot still used by an old active session → entry denied and gate stays closed, even if the new booking's entry window has begun.
- Failed barrier acknowledgement → no successful access state transition; event is saved for staff handling.
- No compatible alternate slot during overstay → reservation enters `REASSIGNMENT_PENDING`; staff alert is created and the reservation ID remains stable.
