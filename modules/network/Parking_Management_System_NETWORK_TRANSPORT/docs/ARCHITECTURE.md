# Parking Management System — Architecture and Lifecycle

## Boundary and ownership

This application is one independently operated Parking Management Service for one facility. It owns its local configuration, slot inventory, reservations, vehicle plate bindings, parking sessions, mock-payment records, gate device registry, gate-command ledger, notifications, operational alerts, assignment history, and audit logs. It does not include a customer frontend, platform/discovery module, LLM agents, or a platform identity database. A platform can call the service's API and supply signed customer identity tokens; the service stores a `user_ref`, not the user's password.

Run one configured service instance and one facility database per facility. Do not point two independent facilities at the same database. Separate file paths plus `FACILITY_ID`/configuration give a clean facility boundary without copying the source tree per facility.

## Layers inside this folder

- **API and identity boundary** (`app/main.py`, `app/security.py`): validates inputs and caller roles; does not decide availability or gate authorization on its own.
- **Domain/service layer** (`app/services/parking_service.py`): owns reservation rules, state transitions, interval locking, fee calculation, entry/exit decisions, no-show processing, and reassignments.
- **Persistence** (`app/models.py`, `app/database.py`): separate records for operational slot state, reservations, sessions, payments, gate commands and audit/notification records.
- **Adapters** (`app/adapters.py`): mock payment provider and barrier simulator for local tests; HTTP barrier-controller bridge for hardware integration.

## State separation

A slot has a *stable operational status*, not a global booked/free state:

- `ACTIVE`: can be assigned if there is no interval conflict.
- `INACTIVE`: excluded from availability.
- `MAINTENANCE`: excluded from availability.

Availability is computed over a requested half-open interval `[start_at, end_at)` and considers held/confirmed/pending reservations, their duration-dependent protected buffers, active sessions, and slot status. Reservation conflict checking and hold insertion happen in the same write transaction.

### Reservation lifecycle

- `HELD`: temporary 5-minute interval hold while checkout/payment is completed.
- `CONFIRMED`: payment succeeded and an opaque QR credential was issued once.
- `EXPIRED`: unpaid hold expired.
- `NO_SHOW`: confirmed user did not enter by the entry deadline.
- `REASSIGNMENT_PENDING`: an overstay impacted the reservation and no compatible slot was currently available.
- `COMPLETED`: the parking session closed successfully.
- `CANCELLED`: reserved for schema extensibility; customer cancellation/refund is intentionally not implemented in this prototype.

### Session lifecycle

`ENTRY_PENDING → ACTIVE → OVERSTAY (when protected end passes) → EXIT_PENDING → CLOSED`

A gate acknowledgement is required before entry becomes active or exit becomes closed. Failed/ambiguous gate operations remain visible in the gate-command ledger and are not silently treated as completed.

## Time policy

- Every API reservation timestamp must include a timezone offset. Timestamps are normalized to UTC for persistence; facility operating hours are interpreted in the facility's IANA timezone.
- Reservation duration is limited to 15 minutes–24 hours.
- Protected release time = booked end + the facility's duration-based buffer policy. Defaults are 7 minutes for bookings up to 30 minutes, 10 minutes for 31–60 minutes, 15 minutes over 60 minutes. Staff can change the facility policy; each reservation snapshots the buffer so existing bookings do not silently change.
- The 5-minute checkout hold prevents concurrent callers from taking the same time interval while the initial payment is being attempted.
- Entry window opens 15 minutes before the booking start and closes at the earlier of configured entry deadline or booking end.
- Overstay means the active session has passed its protected release time. The worker marks it and attempts alternative slot assignment for affected future reservations. It does not falsely set an overstaying slot as free.

## QR and physical access sequence

1. Payment success yields a high-entropy random token. Only its SHA-256 hash is persisted; the raw token is returned once.
2. At the entry gate, the service authenticates that gate credential and direction. It then verifies QR hash, exact normalized plate, facility status, reservation state/time window, and that the assigned slot has no other live session.
3. A durable command row is created before an adapter receives a gate-open command. Acknowledgement transitions the session from `ENTRY_PENDING` to `ACTIVE` and records entry time.
4. At exit, the same QR hash must resolve to the same reservation and an active session; exact plate match is required again. The service calculates actual duration and fee, records a mock positive adjustment if applicable, then requests barrier opening.
5. Only an acknowledged exit transitions the session to `CLOSED` and the reservation to `COMPLETED`. A failed exit leaves the session live so staff can revalidate and retry; a closed session rejects QR replay.
6. Lost QR is handled through a staff-only route requiring plate match, a declared identity verification method/reference, and a reason. The attestation and action are logged; the route does not bypass normal access/session rules.

## Barrier bridge contract

When `BARRIER_CONTROLLER_URL` is configured, the service sends:

```http
POST {BARRIER_CONTROLLER_URL}/commands/open
Authorization: Bearer {BARRIER_CONTROLLER_TOKEN}
Idempotency-Key: {command_id}
Content-Type: application/json

{"command_id":"...","gate_id":"ENTRY-1","direction":"ENTRY"}
```

Expected response is JSON with `{"acknowledged": true, "controller_reference": "..."}`. On failure or timeout the service records a failed command and does not report success. Timeout is an ambiguous physical result, so the external bridge must persist and deduplicate command IDs, expose trustworthy acknowledgements and have a safe manual/physical override policy. The service does not directly toggle GPIOs or claim to control an unconfigured motor.

## Scheduled processing

A background worker performs a maintenance pass at `WORKER_INTERVAL_SECONDS`:
- expires uncompleted 5-minute holds,
- marks confirmed bookings as no-shows after their entry deadline if there is no session,
- marks live sessions as overstays after protected end,
- attempts compatible slot reassignment for affected future reservations,
- records alerts and notifications when manual staff action is required.

Staff may trigger the same pass with `POST /staff/process-events`.

## Prototype boundary

- Mock payment provider only; no real money is processed.
- No cancellation/refund API or provider reconciliation/webhooks in this scope.
- Gate bridge contract is implemented but real controller hardware was not available for physical validation.
- SQLite tables are created at startup; a production migration process and non-SQLite load testing are not included.
