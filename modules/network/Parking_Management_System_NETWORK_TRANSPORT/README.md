# Parking Management System — Standalone Service

This folder is the **Parking Management System for one parking facility**. It is intentionally separate from the user-facing frontend, AI/Supervisor agents, parking-network discovery, and platform identity service. It owns the local facility configuration, inventory, reservations, sessions, access decisions, staff operations, and facility database.


## Implemented workflow

1. A staff member configures the facility, operating hours, pricing, slots, floor/zone, supported vehicle type, and optional features (`COVERED`, `EV`, `ACCESSIBLE`).
2. A customer identity supplied as a signed bearer token registers a vehicle/plate. This service does not create or store platform user passwords.
3. Availability is calculated for a **specific time interval**, considering operational status, vehicle type, requested features, holds, confirmed reservations, active sessions, operating hours, and a protected buffer. Slots do not have a permanent global `BOOKED` state.
4. Creating a reservation creates an atomic **5-minute HOLD**. Payment success confirms the reservation; a strong random opaque QR credential is returned once. Only its SHA-256 hash is stored.
5. A gate request validates the gate's device credential and direction, QR token, registered vehicle plate, facility status, reservation status/time window, and whether the allocated slot is still occupied. The backend—not an LLM—decides whether an entry is authorized.
6. Entry opens a gate through an adapter and transitions the session to `ACTIVE`. The same QR credential is used for exit, where the registered plate and active session are checked again.
7. Exit calculates the actual entry-to-exit duration and fee. The prototype mock payment adapter records any positive fee adjustment before requesting gate opening. Session closure occurs only after the barrier adapter acknowledges the exit command.
8. Before readiness the PMS reconciles durable deadlines when maintenance is enabled, then a periodic worker expires unpaid holds, marks bookings as `NO_SHOW` after their entry deadline, marks sessions as `OVERSTAY` after the configured protected end, and tries to reassign future affected reservations. Reservation IDs remain unchanged; assignment history and customer notifications are written. If no compatible slot exists, an open operational alert and `REASSIGNMENT_PENDING` reservation are created for staff intervention.
9. Staff can use an audited, identity-verified access fallback when the customer cannot show the QR; create an audited walk-in/manual booking; resolve a pending reassignment or operational alert; inspect alerts, gate commands, payment ledger, audit logs and metrics; and retry failed entry-gate commands.

## Repository layout

```text
Parking_Management_System/
├── app/
│   ├── main.py                 # FastAPI API boundary and background worker
│   ├── config.py               # Environment and safety validation
│   ├── database.py             # Facility-local database engine/session
│   ├── models.py               # Facility-local schema and lifecycle records
│   ├── schemas.py              # Input validation
│   ├── security.py             # JWT validation and role checks
│   ├── adapters.py             # Mock payment/gate and HTTP gate bridge
│   ├── services/
│   │   └── parking_service.py  # Availability, reservations, access, sessions, overstay
│   └── vision/
├── scripts/
│   └── seed_demo.py            # Idempotently creates sample slots
├── tests/
│   ├── conftest.py
│   └── test_full_parking_system.py
├── runtime_data/               # Local SQLite runtime data; ignored by Git
├── .env.example
├── requirements.txt
└── README.md
```

## Requirements and local setup

- Python 3.11 or newer recommended.
- Default local storage is SQLite at `runtime_data/parking/parking.db`. The parent directory is created automatically.

### Windows PowerShell

```powershell
cd Parking_Management_System
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
Copy-Item .env.example .env
python -m scripts.seed_demo
uvicorn app.main:app --reload
```

### Linux

```bash
cd Parking_Management_System
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
python -m scripts.seed_demo
uvicorn app.main:app --reload
```

Open `http://127.0.0.1:8000/docs` for the API interface. Do not expose the development server directly to the internet.

## Local demonstration sequence

The default configuration is intentionally a local-development setup: signed development tokens are available at `/dev/token`, gate scans can use the shared `DEVICE_API_TOKEN` for an unregistered demo gate, the barrier is simulated, and payment is mocked. This makes the complete software state machine testable without real accounts, money, cameras, or motors.

1. Request a customer token at `POST /dev/token` with `{"subject":"customer-1","role":"CUSTOMER"}`. Use the returned bearer token in the `Authorization` header.
2. Request a staff token the same way with role `STAFF` to create slots and configure gates.
3. Register a vehicle via `POST /vehicles`, e.g. `{"plate_number":"TS09AB1234","vehicle_type":"CAR"}`.
4. Check `GET /availability` with timezone-aware `start_at`, `end_at`, `vehicle_type=CAR`, and optional comma-separated `features`.
5. Create a hold at `POST /reservations/hold` with `vehicle_id`, `slot_code`, `start_at`, and `end_at`. Datetimes **must include a timezone offset**, such as `2026-10-22T10:00:00+05:30`.
6. Call `POST /reservations/{reservation_id}/payment`. On successful mock payment, save the returned `qr_token`—the raw credential is intentionally never returned again.
7. For the simplest local gate test, send `POST /access/entry` with `qr_token`, `observed_plate`, and `gate_id`, plus `X-Device-Token: dev-device-token-change-me`. The returned `barrier_opened` is simulated, not a motor operation.
8. Exit through `POST /access/exit` using the **same QR token**, exact registered plate, and an exit gate ID. The response includes actual duration, calculated fee and session state.
9. Inspect `GET /reservations`, `GET /notifications`, `GET /staff/alerts`, `GET /staff/audit-logs`, and `GET /staff/metrics` as appropriate for the caller's role.


### Per-gate credentials

For a stronger local setup, staff can call `POST /staff/gates` with a unique `gate_id` and direction `ENTRY`, `EXIT`, or `BOTH`. The service returns a cryptographically random per-gate token exactly once and stores only its hash. Send that token as `X-Device-Token`. A registered gate cannot use the shared development credential to bypass its own direction/token restriction. Staff can disable a gate or rotate its token using the corresponding `/staff/gates/...` routes.

## Critical policy details

- **Reservation interval semantics:** uses `[start_at, end_at)` intervals. A 10:00–11:00 reservation and 11:10–12:00 reservation are compatible under the configured short-reservation 7-minute buffer only if they do not overlap each other's protected interval; the actual end buffer is 7, 10, or 15 minutes according to booked duration.
- **Buffers:** facility policy defaults are duration `<= 30 minutes` → 7 minutes; `31–60 minutes` → 10 minutes; `> 60 minutes` → 15 minutes. Staff can tune the three values through `PATCH /facility`. Each reservation snapshots the buffer accepted at booking time, so a later policy change does not silently alter that booking.
- **Entry:** allowed from `start_at - EARLY_ENTRY_MINUTES` until `entry_deadline`, which is the earlier of `start_at + ENTRY_WINDOW_MINUTES` or the reservation end.
- **No-show:** the worker changes a confirmed reservation to `NO_SHOW` after the entry deadline if no session was created.
- **Overstay:** an active vehicle that remains after the protected end blocks new allocations on that slot. Affected future reservations are reassigned to an available slot of the same vehicle type, prioritizing exact features then the closest feature set. If none is available, staff action is required.
- **Same QR at entry and exit:** the token is random and opaque, and its hash is stored. It is valid for entry only while the reservation is confirmed and within the entry window; after entry it can be used to validate the matching active session's exit; after closure it is rejected.
- **Database concurrency:** reservation creation serializes the interval conflict check and insertion (SQLite `BEGIN IMMEDIATE`; row locking for non-SQLite dialects). Deployments using another database must verify its transaction/isolation settings under load.
- **Auditability:** staff fallbacks, gate registration/rotation, manual bookings, manual reassignments, rejected scans, state transitions and hardware command failures are recorded.

## API groups

See [`docs/API_GUIDE.md`](docs/API_GUIDE.md) for routes and a full booking/entry/exit walkthrough. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for the lifecycle model and ownership boundary.

## Testing

Run the complete master audit from the project root:

```bash
python -m pytest tests/test_full_parking_system.py -v
```


## Integration boundary and deliberately deferred production work

This deliverable implements the service logic and testable adapters, but cannot demonstrate physical operation without the target equipment. Before a real facility deployment:

- Connect a real payment provider and implement signed callbacks/webhooks, durable idempotency, settlement reconciliation and refunds. Cancellation/refund flows were explicitly deferred for the research prototype.
- Deploy a trusted gate-controller bridge satisfying the HTTP contract described in `docs/ARCHITECTURE.md`; controller firmware must durably deduplicate the supplied `Idempotency-Key`, report acknowledgements accurately, and fail safe on network/power faults.
- Disable development auth and shared demo device tokens, use strong secrets, TLS, secret management, backups, monitoring, access controls and an operational incident process.
- If using a non-SQLite production database, add and run migrations and load tests. Schema is currently created on startup for this prototype; there is no Alembic migration history.

The application intentionally refuses `APP_ENV=production` startup while the payment adapter is still mock-only. This is a guard against interpreting the prototype as production-ready.

## Active-session extensions

Per-facility PMS instances may set `PARKFLOW_FREE_EXTENSION_MAX_MINUTES` (0 by default; 1–120 enables a maximum per request). The existing rate snapshot and started-hour billing determine the additional charge. A customer can extend before the scheduled end only when the incremental charge is zero, the facility and slot are operational, opening hours permit it, and neither the slot nor the vehicle has a conflicting reservation. The original buffer and QR credential are retained. Confirmation includes the original end timestamp so stale/concurrent quotes cannot add time twice. Additional paid time is quoted but cannot be confirmed; payment settlement, refunds and provider reconciliation are not implemented for extensions.

Customer bearer endpoints:
- `POST /reservations/{id}/extension/preview` with `{"minutes":10}`
- `POST /reservations/{id}/extension/confirm` with the quote's UTC `previous_end_at` and `new_end_at`.
