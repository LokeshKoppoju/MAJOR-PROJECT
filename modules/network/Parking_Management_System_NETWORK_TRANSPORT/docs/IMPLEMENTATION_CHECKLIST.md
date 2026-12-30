# Implementation Checklist and Verification

This checklist maps the agreed standalone Parking Management System requirements to the implementation. It describes the **software prototype scope**; the external physical equipment and payment contracts still need real deployment/integration before production use.

| Requirement | Implementation | Verification |
|---|---|---|
| One independently owned facility database | `app/database.py`, `FACILITY_ID`, `DATABASE_URL`; facility-local tables only | Test fixture initializes an isolated SQLite DB |
| Facility status, location, timezone, hours and base pricing | `Facility`, `GET/PATCH /facility` | Facility configuration + availability tests |
| Slot identity, floor/zone, vehicle type, features and operational status | `ParkingSlot`, `POST/PATCH/GET /slots` | Shared end-to-end suite |
| Interval-aware availability (not global BOOKED/FREE) | `list_available_slots`, `_slot_conflicts` | `test_booking_entry_exit_and_qr_replay`, buffer tests |
| Configurable duration-based buffer | Facility fields in `Facility`, `PATCH /facility` | `test_facility_buffer_policy_is_configurable_and_snapshotted` |
| Buffer and price promise retained per reservation | `buffer_minutes_snapshot`, `price_per_hour_snapshot` | Buffer policy + price snapshot tests |
| Atomic 5-minute hold and collision prevention | `create_hold`, write/row locks and database constraints | `test_hold_payment_retry_and_five_minute_expiry`, `test_concurrent_interval_hold_has_single_winner` |
| Timezone-aware booking window; entry deadline | Pydantic validation and `_assert_access_window` | End-to-end reservation/access tests |
| Booking payment success/failure and one-time QR issuance | `Payment`, mock adapter, hashed opaque token | Payment retry and end-to-end tests |
| Vehicle registration and plate ownership protection | `Vehicle`, unique plate constraint | `test_a_vehicle_plate_cannot_be_registered_to_two_users` |
| QR sharing protection through plate match | entry/exit exact plate checks | End-to-end plate mismatch test |
| QR replay protection for entry and exit | reservation hash + session state machine | end-to-end replay test |
| Trusted gate identity and per-gate direction | `GateDevice`, hashed token, staff gate routes | `test_registered_gate_has_bound_token_and_direction` |
| Entry and exit authorization is backend-owned | `access_entry`, `access_exit`; no LLM authority | end-to-end tests |
| Physical session lifecycle | `ParkingSession`, gate acknowledgement-gated transitions | booking/entry/exit and barrier failure tests |
| Slot remains blocked if prior live session has not cleared | explicit active-session gate guard | `test_access_never_opens_gate_into_slot_with_live_previous_session` |
| Actual-duration fee calculation | recorded entry/exit timestamps + hour-ceiling pricing | booking/exit and price-snapshot tests |
| Exit adjustment failure/retry | payment ledger and live-session retention | `test_exit_barrier_failure_does_not_close_session_and_can_be_revalidated` |
| No-show expiry | scheduled maintenance pass | `test_no_show_expires_booking_and_slot_becomes_available` |
| Overstay marking and future reassignment | `process_time_events`, assignment history and notifications | `test_overstay_reassigns_future_reservation_preserving_id` |
| Staff resolution if no alternative slot exists | `REASSIGNMENT_PENDING`, alerts and manual assignment | `test_overstay_without_alternative_requires_staff_reassignment` |
| Lost QR / phone fallback | staff-only identity-attested path + audit | `test_staff_fallback_is_authenticated_and_audited` |
| Staff-only manual/walk-in booking | dedicated endpoint and audit event | `test_staff_manual_walk_in_booking_is_audited` |
| Failed gate command operations | command ledger, retry path and alert resolution | barrier-failure test |
| Audit logs and user notifications | `AuditLog`, `Notification`, polling/read routes | staff fallback, overstay, session tests |
| Automated maintenance worker | async lifespan worker + manual trigger | time-event tests with worker deterministic call |
| Strict development/production separation | dev tokens limited to local/test; startup refuses production while mock payments are wired | config validation + code review; physical production deployment not claimed |

## Explicitly deferred in the agreed prototype scope

- User-initiated reservation cancellation, refund processing and refund policy.
- Real payment processor SDK, signed provider callbacks/webhooks, durable provider idempotency, payment settlement reconciliation and recovery.
- Actual relay/PLC/motor operation, controller firmware and physical fail-safe tests.
- Production migration history, multi-process/production-database load testing, deployment secrets, TLS, backups and operations hardening.

The first two items were explicitly retained as future scope in the project requirements. The remaining items require real deployment infrastructure that is not present in a code-only deliverable. The service has explicit adapters/contracts and rejects production mode while the payment provider remains mock-only.
