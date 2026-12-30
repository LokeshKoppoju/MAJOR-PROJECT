"""Complete A-to-Z audit for the standalone Parking Management System.

Run from the project root:
    python -m pytest tests/test_full_parking_system.py -v

The suite uses an isolated SQLite test database and mock payment/barrier adapters.
"""
from datetime import datetime, timedelta, timezone

from app import adapters
from app.database import SessionLocal
from app.models import GateCommand, ParkingSession, Reservation, Vehicle
from app.security import create_token
from app.services.parking_service import process_time_events
from .conftest import auth, device_headers


def future_start(minutes=5):
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).replace(second=0, microsecond=0)


def test_booking_entry_exit_and_qr_replay(client, helpers):
    helpers["create_slot"]("A01", features=["COVERED"], price=40)
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "A01", start, end)
    assert hold["status"] == "HELD"
    assert hold["hold_duration_minutes"] == 5
    assert payment["reservation"]["status"] == "CONFIRMED"
    qr = payment["qr_token"]
    assert qr

    # Booking slot is reserved by time interval, not a global BOOKED slot state.
    availability = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": end.isoformat(), "vehicle_type": "CAR"})
    assert availability.status_code == 200
    assert all(slot["slot_code"] != "A01" for slot in availability.json()["slots"])

    device = device_headers()
    wrong_plate = client.post("/access/entry", headers=device, json={
        "qr_token": qr, "observed_plate": "TS10ZZ9999", "gate_id": "ENTRY-1"})
    assert wrong_plate.status_code == 403

    entered = client.post("/access/entry", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
    assert entered.status_code == 200, entered.text
    assert entered.json()["session_status"] == "ACTIVE"
    assert entered.json()["barrier_opened"] is True

    duplicate_entry = client.post("/access/entry", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
    assert duplicate_entry.status_code == 200
    assert duplicate_entry.json()["status"] == "ALREADY_ENTERED"
    assert duplicate_entry.json()["barrier_opened"] is False

    exited = client.post("/access/exit", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-1"})
    assert exited.status_code == 200, exited.text
    assert exited.json()["session_status"] == "CLOSED"
    assert exited.json()["calculated_fee"] >= 0

    replay = client.post("/access/exit", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-1"})
    assert replay.status_code == 409


def test_hold_payment_retry_and_five_minute_expiry(client, helpers, monkeypatch):
    helpers["create_slot"]("A01")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(60)
    end = start + timedelta(minutes=45)
    hold_response = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "A01",
        "start_at": start.isoformat(), "end_at": end.isoformat()})
    assert hold_response.status_code == 201
    reservation_id = hold_response.json()["reservation_id"]

    monkeypatch.setattr(adapters, "payment_provider", adapters.MockPaymentProvider("failure"))
    failed = client.post(f"/reservations/{reservation_id}/payment", headers=auth())
    assert failed.status_code == 200
    assert failed.json()["payment_status"] == "FAILED"
    assert failed.json()["qr_token"] is None

    monkeypatch.setattr(adapters, "payment_provider", adapters.MockPaymentProvider("success"))
    succeeded = client.post(f"/reservations/{reservation_id}/payment", headers=auth())
    assert succeeded.status_code == 200
    assert succeeded.json()["payment_status"] == "SUCCEEDED"
    assert succeeded.json()["qr_token"]

    # A different hold expires based on the backend clock, not a frontend timer.
    second_vehicle = helpers["create_vehicle"](user="customer-2", plate="KA03CD9876")
    other_start = start + timedelta(hours=3)
    other_end = other_start + timedelta(minutes=30)
    second = client.post("/reservations/hold", headers=auth("customer-2"), json={
        "vehicle_id": second_vehicle["vehicle_id"], "slot_code": "A01",
        "start_at": other_start.isoformat(), "end_at": other_end.isoformat()})
    assert second.status_code == 201
    with SessionLocal() as db:
        record = db.get(Reservation, second.json()["reservation_id"])
        past = record.hold_expires_at + timedelta(seconds=1)
        summary = process_time_events(db, now=past)
        db.refresh(record)
        assert summary["expired_holds"] >= 1
        assert record.status == "EXPIRED"


def test_interval_buffer_and_vehicle_double_booking_protection(client, helpers):
    helpers["create_slot"]("A01", price=50)
    helpers["create_slot"]("A02", price=50)
    vehicle1 = helpers["create_vehicle"](user="customer-1", plate="TS09AB1234")
    vehicle2 = helpers["create_vehicle"](user="customer-2", plate="KA03CD9876")
    start = future_start(120)
    end = start + timedelta(minutes=60)
    helpers["hold_and_pay"]("customer-1", vehicle1, "A01", start, end)

    too_soon_start = end + timedelta(minutes=5)
    too_soon = client.post("/reservations/hold", headers=auth("customer-2"), json={
        "vehicle_id": vehicle2["vehicle_id"], "slot_code": "A01",
        "start_at": too_soon_start.isoformat(), "end_at": (too_soon_start + timedelta(minutes=30)).isoformat()})
    assert too_soon.status_code == 409

    allowed_start = end + timedelta(minutes=10)
    allowed = client.post("/reservations/hold", headers=auth("customer-2"), json={
        "vehicle_id": vehicle2["vehicle_id"], "slot_code": "A01",
        "start_at": allowed_start.isoformat(), "end_at": (allowed_start + timedelta(minutes=30)).isoformat()})
    assert allowed.status_code == 201, allowed.text

    # Same registered vehicle may not book overlapping slots at the same facility.
    other_slot_duplicate = client.post("/reservations/hold", headers=auth("customer-1"), json={
        "vehicle_id": vehicle1["vehicle_id"], "slot_code": "A02",
        "start_at": (start + timedelta(minutes=15)).isoformat(),
        "end_at": (end + timedelta(minutes=15)).isoformat()})
    assert other_slot_duplicate.status_code == 409


def test_overstay_reassigns_future_reservation_preserving_id(client, helpers):
    helpers["create_slot"]("A01", features=["COVERED"], price=40)
    helpers["create_slot"]("A02", features=["COVERED"], price=40)
    first_vehicle = helpers["create_vehicle"](user="customer-1", plate="TS09AB1234")
    second_vehicle = helpers["create_vehicle"](user="customer-2", plate="KA03CD9876")
    first_start = future_start(3)
    first_end = first_start + timedelta(minutes=60)
    first_hold, first_payment = helpers["hold_and_pay"]("customer-1", first_vehicle, "A01", first_start, first_end)
    qr = first_payment["qr_token"]
    entry = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
    assert entry.status_code == 200, entry.text

    # Exactly the protected boundary is a valid next reservation start.
    from app.services.parking_service import protected_end, as_utc_naive
    protected = protected_end(as_utc_naive(first_start), as_utc_naive(first_end)).replace(tzinfo=timezone.utc)
    second_start = protected
    second_end = second_start + timedelta(minutes=60)
    second_hold, second_payment = helpers["hold_and_pay"]("customer-2", second_vehicle, "A01", second_start, second_end)
    reservation_id = second_hold["reservation_id"]
    assert second_payment["reservation"]["slot_code"] == "A01"

    with SessionLocal() as db:
        future_now = protected_end(as_utc_naive(first_start), as_utc_naive(first_end)) + timedelta(seconds=2)
        summary = process_time_events(db, now=future_now)
        updated = db.get(Reservation, reservation_id)
        db.refresh(updated)
        assert updated.status == "CONFIRMED"
        assert updated.slot.slot_code == "A02"
        assert summary["overstays_marked"] >= 1
        assert summary["reservations_reassigned"] >= 1
        assert updated.id == reservation_id

    assignments = client.get(f"/reservations/{reservation_id}/assignments", headers=auth("customer-2"))
    assert assignments.status_code == 200
    assert assignments.json()["assignments"][-1]["from_slot"] == "A01"
    assert assignments.json()["assignments"][-1]["to_slot"] == "A02"


def test_no_show_expires_booking_and_slot_becomes_available(client, helpers):
    helpers["create_slot"]("A01")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(60)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "A01", start, end)
    assert payment["reservation"]["status"] == "CONFIRMED"
    with SessionLocal() as db:
        record = db.get(Reservation, hold["reservation_id"])
        summary = process_time_events(db, now=record.entry_deadline + timedelta(seconds=1))
        db.refresh(record)
        assert record.status == "NO_SHOW"
        assert summary["no_shows"] == 1

    free = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": end.isoformat(), "vehicle_type": "CAR"})
    assert free.status_code == 200
    assert any(s["slot_code"] == "A01" for s in free.json()["slots"])


def test_staff_fallback_is_authenticated_and_audited(client, helpers):
    helpers["create_slot"]("A01")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "A01", start, end)
    request = {
        "direction": "ENTRY", "reservation_id": hold["reservation_id"],
        "observed_plate": "TS09AB1234", "gate_id": "ENTRY-STAFF-1",
        "verification_method": "GOVERNMENT_ID", "verification_reference": "ID-checked-in-person",
        "reason": "Customer phone battery is dead and QR cannot be displayed.",
    }
    fallback = client.post("/staff/access-fallback", headers=auth("staff-1", "STAFF"), json=request)
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["staff_fallback"] is True
    audit_logs = client.get("/staff/audit-logs", headers=auth("staff-1", "STAFF"))
    assert audit_logs.status_code == 200
    types = {item["event_type"] for item in audit_logs.json()["logs"]}
    assert "STAFF_IDENTITY_VERIFICATION_ATTESTED" in types
    assert "STAFF_ACCESS_FALLBACK_USED" in types


def test_barrier_failure_keeps_entry_pending_and_retry_is_safe(client, helpers, monkeypatch):
    helpers["create_slot"]("A01")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "A01", start, end)
    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("failure"))
    body = {"qr_token": payment["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"}
    failed = client.post("/access/entry", headers=device_headers(), json=body)
    assert failed.status_code == 503

    with SessionLocal() as db:
        session = db.query(ParkingSession).filter(ParkingSession.reservation_id == hold["reservation_id"]).one()
        assert session.status == "ENTRY_PENDING"
        command = db.query(GateCommand).filter_by(
            session_id=session.id, direction="ENTRY").one()
        command_id = command.id

    staff_headers = auth("staff-1", "STAFF")
    command_list = client.get("/staff/gate-commands", headers=staff_headers, params={"status_filter": "FAILED"})
    assert command_list.status_code == 200, command_list.text
    assert any(item["command_id"] == command_id for item in command_list.json()["commands"])
    payment_list = client.get("/staff/payments", headers=staff_headers, params={"status_filter": "SUCCEEDED"})
    assert payment_list.status_code == 200, payment_list.text
    assert any(item["reservation_id"] == hold["reservation_id"] for item in payment_list.json()["payments"])
    alerts = client.get("/staff/alerts", headers=staff_headers)
    assert alerts.status_code == 200, alerts.text
    gate_alert = next(item for item in alerts.json()["alerts"] if item["event_type"] == "BARRIER_COMMAND_FAILED")
    resolved = client.post(f"/staff/alerts/{gate_alert['id']}/resolve", headers=staff_headers, json={
        "resolution": "Inspected simulated controller failure and restored the gate adapter."})
    assert resolved.status_code == 200, resolved.text
    assert resolved.json()["status"] == "RESOLVED"

    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("success"))
    retried = client.post(f"/staff/gate-commands/{command_id}/retry", headers=auth("staff-1", "STAFF"))
    assert retried.status_code == 200, retried.text
    assert retried.json()["session_status"] == "ACTIVE"


def test_staff_manual_walk_in_booking_is_audited(client, helpers):
    helpers["create_slot"]("W01", vehicle_type="CAR", features=["COVERED"])
    start = future_start(5)
    end = start + timedelta(minutes=45)
    response = client.post("/staff/manual-bookings", headers=auth("staff-1", "STAFF"), json={
        "user_ref": "walk-in:ticket-501", "plate_number": "AP09XY7788", "vehicle_type": "CAR",
        "slot_code": "W01", "start_at": start.isoformat(), "end_at": end.isoformat(),
    })
    assert response.status_code == 201, response.text
    booking = response.json()["booking"]
    assert response.json()["manual_booking"] is True
    assert booking["reservation"]["status"] == "CONFIRMED"
    assert booking["qr_token"]
    logs = client.get("/staff/audit-logs", headers=auth("staff-1", "STAFF")).json()["logs"]
    assert any(row["event_type"] == "STAFF_MANUAL_BOOKING" for row in logs)
    assert all(row["actor_ref"] != "walk-in:ticket-501" for row in logs if row["event_type"] in {
        "RESERVATION_HOLD_CREATED", "BOOKING_CONFIRMED", "STAFF_MANUAL_BOOKING"})


def test_overstay_without_alternative_requires_staff_reassignment(client, helpers):
    helpers["create_slot"]("A01", features=["COVERED"])
    helpers["create_slot"]("A02", features=["COVERED"])
    # Disable the only alternative while keeping it in inventory for staff to bring online later.
    changed = client.patch("/slots/A02", headers=auth("staff-1", "STAFF"), json={"operational_status": "MAINTENANCE"})
    assert changed.status_code == 200
    vehicle_a = helpers["create_vehicle"](user="customer-1", plate="TS09AB1234")
    vehicle_b = helpers["create_vehicle"](user="customer-2", plate="KA03CD9876")
    start = future_start(3)
    end = start + timedelta(minutes=60)
    _, payment_a = helpers["hold_and_pay"]("customer-1", vehicle_a, "A01", start, end)
    entry = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": payment_a["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
    assert entry.status_code == 200
    from app.services.parking_service import as_utc_naive, protected_end
    start_b = protected_end(as_utc_naive(start), as_utc_naive(end)).replace(tzinfo=timezone.utc)
    end_b = start_b + timedelta(minutes=60)
    hold_b, _ = helpers["hold_and_pay"]("customer-2", vehicle_b, "A01", start_b, end_b)
    with SessionLocal() as db:
        process_time_events(db, now=as_utc_naive(start_b) + timedelta(seconds=2))
        pending = db.get(Reservation, hold_b["reservation_id"])
        assert pending.status == "REASSIGNMENT_PENDING"

    alerts = client.get("/staff/alerts", headers=auth("staff-1", "STAFF")).json()["alerts"]
    assert any(a["event_type"] == "REASSIGNMENT_REQUIRED" and a["entity_id"] == hold_b["reservation_id"] for a in alerts)
    activate = client.patch("/slots/A02", headers=auth("staff-1", "STAFF"), json={"operational_status": "ACTIVE"})
    assert activate.status_code == 200
    assigned = client.post(f"/staff/reassignments/{hold_b['reservation_id']}/assign",
                           headers=auth("staff-1", "STAFF"),
                           json={"slot_code": "A02", "reason": "Equivalent slot brought online after staff inspection."})
    assert assigned.status_code == 200, assigned.text
    assert assigned.json()["slot_code"] == "A02"
    assert assigned.json()["reservation_id"] == hold_b["reservation_id"]


def test_concurrent_interval_hold_has_single_winner(client, helpers):
    from concurrent.futures import ThreadPoolExecutor
    from app.services.parking_service import create_hold, ParkingError

    helpers["create_slot"]("A01")
    v1 = helpers["create_vehicle"](user="customer-1", plate="TS09AB1234")
    v2 = helpers["create_vehicle"](user="customer-2", plate="KA03CD9876")
    start = future_start(120)
    end = start + timedelta(minutes=45)

    def attempt(user, vehicle):
        with SessionLocal() as db:
            try:
                return create_hold(db, user, vehicle["vehicle_id"], "A01", start, end)
            except ParkingError as exc:
                return {"error": exc.status_code, "detail": exc.detail}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda args: attempt(*args), [("customer-1", v1), ("customer-2", v2)]))
    winners = [r for r in results if "reservation_id" in r]
    losers = [r for r in results if "error" in r]
    assert len(winners) == 1, results
    assert len(losers) == 1, results
    assert losers[0]["error"] == 409


def test_access_never_opens_gate_into_slot_with_live_previous_session(client, helpers, monkeypatch):
    from app.services import parking_service
    from app.services.parking_service import as_utc_naive, protected_end

    helpers["create_slot"]("A01")
    vehicle_a = helpers["create_vehicle"](user="customer-1", plate="TS09AB1234")
    vehicle_b = helpers["create_vehicle"](user="customer-2", plate="KA03CD9876")
    start_a = future_start(5)
    end_a = start_a + timedelta(minutes=60)
    hold_a, paid_a = helpers["hold_and_pay"]("customer-1", vehicle_a, "A01", start_a, end_a)
    protected_a = protected_end(as_utc_naive(start_a), as_utc_naive(end_a))
    start_b = protected_a.replace(tzinfo=timezone.utc)
    end_b = start_b + timedelta(minutes=60)
    hold_b, paid_b = helpers["hold_and_pay"]("customer-2", vehicle_b, "A01", start_b, end_b)

    # Simulate the facility clock deterministically: A entered on its start time.
    simulated_now = as_utc_naive(start_a)
    monkeypatch.setattr(parking_service, "utc_now", lambda: simulated_now)
    entry_a = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": paid_a["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
    assert entry_a.status_code == 200

    # B is inside its permitted early-entry window, but A is physically still active.
    simulated_now = as_utc_naive(end_a) - timedelta(minutes=5)
    denied_b = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": paid_b["qr_token"], "observed_plate": "KA03CD9876", "gate_id": "ENTRY-1"})
    assert denied_b.status_code == 409
    assert "has not been cleared" in denied_b.json()["detail"]

    # Once A's exit is acknowledged, B can use the still-valid QR and the same slot.
    simulated_now = as_utc_naive(end_a) - timedelta(minutes=3)
    exit_a = client.post("/access/exit", headers=device_headers(), json={
        "qr_token": paid_a["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "EXIT-1"})
    assert exit_a.status_code == 200, exit_a.text
    enter_b = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": paid_b["qr_token"], "observed_plate": "KA03CD9876", "gate_id": "ENTRY-1"})
    assert enter_b.status_code == 200, enter_b.text
    assert enter_b.json()["session_status"] == "ACTIVE"


def test_registered_gate_has_bound_token_and_direction(client, helpers):
    entry_gate = client.post("/staff/gates", headers=auth("staff-1", "STAFF"), json={
        "gate_id": "SECURE-ENTRY", "direction": "ENTRY"})
    exit_gate = client.post("/staff/gates", headers=auth("staff-1", "STAFF"), json={
        "gate_id": "SECURE-EXIT", "direction": "EXIT"})
    assert entry_gate.status_code == 201, entry_gate.text
    assert exit_gate.status_code == 201, exit_gate.text
    entry_token = entry_gate.json()["device_token"]
    exit_token = exit_gate.json()["device_token"]
    helpers["create_slot"]("A01")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    _, payment = helpers["hold_and_pay"]("customer-1", vehicle, "A01", start, end)
    scan = {"qr_token": payment["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "SECURE-ENTRY"}

    # The development-wide token cannot bypass a registered gate's individual secret.
    shared = client.post("/access/entry", headers=device_headers(), json=scan)
    assert shared.status_code == 401
    wrong_direction = client.post("/access/exit", headers={"X-Device-Token": entry_token}, json=scan)
    assert wrong_direction.status_code == 403
    entered = client.post("/access/entry", headers={"X-Device-Token": entry_token}, json=scan)
    assert entered.status_code == 200, entered.text
    exit_body = {**scan, "gate_id": "SECURE-EXIT"}
    wrong_token = client.post("/access/exit", headers={"X-Device-Token": entry_token}, json=exit_body)
    assert wrong_token.status_code == 401
    exited = client.post("/access/exit", headers={"X-Device-Token": exit_token}, json=exit_body)
    assert exited.status_code == 200, exited.text


def test_exit_barrier_failure_does_not_close_session_and_can_be_revalidated(client, helpers, monkeypatch):
    from app.services import parking_service

    helpers["create_slot"]("A01", price=40)
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "A01", start, end)
    device = device_headers()
    qr = payment["qr_token"]
    entered = client.post("/access/entry", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
    assert entered.status_code == 200

    # Move simulated time forward so the actual charge exceeds the prepaid minimum hour.
    from app.services.parking_service import as_utc_naive
    with SessionLocal() as db:
        reservation = db.get(Reservation, hold["reservation_id"])
        session = db.query(ParkingSession).filter_by(reservation_id=reservation.id).one()
        entry_time = session.entry_at
    simulated_now = entry_time + timedelta(hours=2, minutes=5)
    monkeypatch.setattr(parking_service, "utc_now", lambda: simulated_now)
    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("failure"))
    failed_exit = client.post("/access/exit", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-1"})
    assert failed_exit.status_code == 503
    with SessionLocal() as db:
        reservation = db.get(Reservation, hold["reservation_id"])
        session = db.query(ParkingSession).filter_by(reservation_id=reservation.id).one()
        assert session.status in {"ACTIVE", "OVERSTAY"}
        assert session.exit_at is None
        assert reservation.amount_paid >= 120.0

    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("success"))
    # Same QR and plate are revalidated; already-paid adjustment is not charged twice.
    result = client.post("/access/exit", headers=device, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-1"})
    assert result.status_code == 200, result.text
    assert result.json()["additional_amount_charged"] == 0.0
    with SessionLocal() as db:
        reservation = db.get(Reservation, hold["reservation_id"])
        session = db.query(ParkingSession).filter_by(reservation_id=reservation.id).one()
        assert session.status == "CLOSED"
        assert session.actual_duration_seconds == int((session.exit_at - session.entry_at).total_seconds())


def test_vehicle_image_routes_are_absent(client):
    paths = client.get('/openapi.json').json()['paths']
    assert not any('/image' in path for path in paths)
    for path in ('/access/entry/image', '/access/exit/image'):
        assert client.post(path).status_code == 404


def test_reservation_price_is_snapshotted_for_exit_fee(client, helpers, monkeypatch):
    from datetime import timezone
    from app.services import parking_service

    helpers["create_slot"]("PRICE01", price=40)
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "PRICE01", start, end)
    entered = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": payment["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "ENTRY-PRICE"})
    assert entered.status_code == 200, entered.text

    # A later price change should apply to new bookings only, not change the customer's contract.
    changed = client.patch("/slots/PRICE01", headers=auth("staff-1", "STAFF"), json={"price_per_hour": 100})
    assert changed.status_code == 200, changed.text

    details = client.get(f"/reservations/{hold['reservation_id']}", headers=auth()).json()
    entry_time = datetime.fromisoformat(details["session"]["entry_at"].replace("Z", "+00:00"))
    simulated_exit = entry_time + timedelta(minutes=75)
    monkeypatch.setattr(parking_service, "utc_now", lambda: simulated_exit.astimezone(timezone.utc).replace(tzinfo=None))
    exited = client.post("/access/exit", headers=device_headers(), json={
        "qr_token": payment["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "EXIT-PRICE"})
    assert exited.status_code == 200, exited.text
    assert exited.json()["calculated_fee"] == 80.0
    assert exited.json()["additional_amount_charged"] == 40.0


def test_default_24_hour_schedule_allows_interval_across_midnight(client, helpers):
    from zoneinfo import ZoneInfo

    helpers["create_slot"]("NIGHT01")
    local_now = datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Kolkata"))
    start = local_now.replace(hour=23, minute=45, second=0, microsecond=0)
    if start <= local_now:
        start += timedelta(days=1)
    end = start + timedelta(minutes=30)
    response = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": end.isoformat(), "vehicle_type": "CAR"})
    assert response.status_code == 200, response.text
    assert any(slot["slot_code"] == "NIGHT01" for slot in response.json()["slots"])


def test_a_vehicle_plate_cannot_be_registered_to_two_users(client, helpers):
    first = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    assert first["active"] is True
    duplicate = client.post("/vehicles", headers=auth("customer-2", "CUSTOMER"), json={
        "plate_number": "TS09AB1234", "vehicle_type": "CAR"})
    assert duplicate.status_code == 409, duplicate.text


def test_facility_buffer_policy_is_configurable_and_snapshotted(client, helpers):
    configured = client.patch("/facility", headers=auth("staff-1", "STAFF"), json={
        "buffer_minutes_le_30": 20,
        "buffer_minutes_31_to_60": 25,
        "buffer_minutes_over_60": 30,
    })
    assert configured.status_code == 200, configured.text
    assert configured.json()["buffer_policy_minutes"] == {
        "duration_le_30": 20, "duration_31_to_60": 25, "duration_over_60": 30,
    }

    helpers["create_slot"]("BUFFER01")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(45)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "BUFFER01", start, end)
    assert hold["buffer_minutes_snapshot"] == 20

    # A new facility policy affects new reservations only; the first booking retains 20 minutes.
    changed = client.patch("/facility", headers=auth("staff-1", "STAFF"), json={
        "buffer_minutes_le_30": 0,
    })
    assert changed.status_code == 200, changed.text
    still_blocked = client.get("/availability", headers=auth(), params={
        "start_at": (end + timedelta(minutes=10)).isoformat(),
        "end_at": (end + timedelta(minutes=40)).isoformat(),
        "vehicle_type": "CAR",
    })
    assert still_blocked.status_code == 200, still_blocked.text
    assert all(slot["slot_code"] != "BUFFER01" for slot in still_blocked.json()["slots"])

    released = client.get("/availability", headers=auth(), params={
        "start_at": (end + timedelta(minutes=21)).isoformat(),
        "end_at": (end + timedelta(minutes=51)).isoformat(),
        "vehicle_type": "CAR",
    })
    assert released.status_code == 200, released.text
    assert any(slot["slot_code"] == "BUFFER01" for slot in released.json()["slots"])


def test_pending_or_failed_gate_command_cannot_be_retargeted_to_another_gate(client, helpers, monkeypatch):
    helpers["create_slot"]("GATE-SWITCH")
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "GATE-SWITCH", start, end)
    staff_headers = auth("staff-1", "STAFF")

    def register_gate(gate_id, direction):
        response = client.post("/staff/gates", headers=staff_headers, json={
            "gate_id": gate_id, "direction": direction,
        })
        assert response.status_code == 201, response.text
        return response.json()["device_token"]

    entry_a = register_gate("ENTRY-SWITCH-A", "ENTRY")
    entry_b = register_gate("ENTRY-SWITCH-B", "ENTRY")
    exit_a = register_gate("EXIT-SWITCH-A", "EXIT")
    exit_b = register_gate("EXIT-SWITCH-B", "EXIT")
    qr = payment["qr_token"]

    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("failure"))
    failed_entry = client.post("/access/entry", headers={"X-Device-Token": entry_a}, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "ENTRY-SWITCH-A"})
    assert failed_entry.status_code == 503
    failed_commands = client.get("/staff/gate-commands", headers=staff_headers, params={"status_filter": "FAILED"}).json()["commands"]
    entry_command_id = next(item["command_id"] for item in failed_commands if item["direction"] == "ENTRY")

    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("success"))
    wrong_entry_gate = client.post("/access/entry", headers={"X-Device-Token": entry_b}, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "ENTRY-SWITCH-B"})
    assert wrong_entry_gate.status_code == 409, wrong_entry_gate.text
    retried_entry = client.post(f"/staff/gate-commands/{entry_command_id}/retry", headers=staff_headers)
    assert retried_entry.status_code == 200, retried_entry.text

    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("failure"))
    failed_exit = client.post("/access/exit", headers={"X-Device-Token": exit_a}, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-SWITCH-A"})
    assert failed_exit.status_code == 503

    monkeypatch.setattr(adapters, "barrier_controller", adapters.MockBarrierController("success"))
    wrong_exit_gate = client.post("/access/exit", headers={"X-Device-Token": exit_b}, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-SWITCH-B"})
    assert wrong_exit_gate.status_code == 409, wrong_exit_gate.text
    retried_exit = client.post("/access/exit", headers={"X-Device-Token": exit_a}, json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-SWITCH-A"})
    assert retried_exit.status_code == 200, retried_exit.text
    assert retried_exit.json()["session_status"] == "CLOSED"


def test_availability_rejects_past_intervals_and_unknown_vehicle_types(client, helpers):
    helpers["create_slot"]("A01")
    now = datetime.now(timezone.utc)
    past_start = (now - timedelta(minutes=10)).replace(second=0, microsecond=0)
    future_end = (now + timedelta(minutes=10)).replace(second=0, microsecond=0)
    past = client.get("/availability", headers=auth(), params={
        "start_at": past_start.isoformat(), "end_at": future_end.isoformat(), "vehicle_type": "CAR"})
    assert past.status_code == 422, past.text

    start = future_start(10)
    invalid_type = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=30)).isoformat(),
        "vehicle_type": "TANK"})
    assert invalid_type.status_code == 422, invalid_type.text


def test_health_and_facility_configuration_are_readable(client):
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"
    assert health.json()["service"] == "parking-management"
    assert health.json()["payment_mode"] == "mock"
    assert health.json()["hardware_mode"] == "simulated"

    facility = client.get("/facility")
    assert facility.status_code == 200
    body = facility.json()
    assert body["status"] == "OPEN"
    assert body["timezone"] == "Asia/Kolkata"
    assert set(body["buffer_policy_minutes"]) == {
        "duration_le_30", "duration_31_to_60", "duration_over_60"
    }


def test_bearer_authentication_and_customer_staff_boundaries(client):
    # Reading inventory requires a customer/staff/admin identity.
    assert client.get("/slots").status_code == 401

    # Customers cannot provision inventory or access staff metrics.
    slot = client.post("/slots", headers=auth("customer-1", "CUSTOMER"), json={
        "slot_code": "CUSTOMER-CANNOT-CREATE",
        "vehicle_type": "CAR",
    })
    assert slot.status_code == 403
    assert client.get("/staff/metrics", headers=auth()).status_code == 403
    assert client.get("/staff/audit-logs", headers=auth()).status_code == 403


def test_customer_cannot_call_staff_manual_booking_or_lost_qr_fallback(client):
    start = future_start(60)
    end = start + timedelta(minutes=30)
    manual = client.post("/staff/manual-bookings", headers=auth(), json={
        "user_ref": "walk-in:test", "plate_number": "TS09AB1234", "vehicle_type": "CAR",
        "slot_code": "A01", "start_at": start.isoformat(), "end_at": end.isoformat(),
    })
    assert manual.status_code == 403

    fallback = client.post("/staff/access-fallback", headers=auth(), json={
        "direction": "ENTRY", "reservation_id": "not-a-real-reservation",
        "observed_plate": "TS09AB1234", "gate_id": "ENTRY-STAFF",
        "verification_method": "GOVERNMENT_ID", "verification_reference": "ID-checked",
        "reason": "Customer does not have access to QR display.",
    })
    assert fallback.status_code == 403


def test_slot_code_normalization_and_duplicate_rejection(client):
    payload = {"slot_code": "audit-a01", "vehicle_type": "car", "features": ["covered"]}
    created = client.post("/slots", headers=auth("staff-1", "STAFF"), json=payload)
    assert created.status_code == 201, created.text
    assert created.json()["slot_code"] == "AUDIT-A01"
    assert created.json()["vehicle_type"] == "CAR"
    assert created.json()["features"] == ["COVERED"]

    duplicate = client.post("/slots", headers=auth("staff-1", "STAFF"), json=payload)
    assert duplicate.status_code == 409


def test_slot_schema_rejects_unsupported_vehicle_type_and_feature(client):
    headers = auth("staff-1", "STAFF")
    invalid_type = client.post("/slots", headers=headers, json={
        "slot_code": "BADTYPE01", "vehicle_type": "TANK",
    })
    assert invalid_type.status_code == 422

    invalid_feature = client.post("/slots", headers=headers, json={
        "slot_code": "BADFEATURE01", "vehicle_type": "CAR", "features": ["WIFI"],
    })
    assert invalid_feature.status_code == 422


def test_availability_filters_features_and_excludes_inactive_slots(client):
    from .conftest import auth as make_auth

    created = client.post("/slots", headers=make_auth("staff-1", "STAFF"), json={
        "slot_code": "COVERED-A", "vehicle_type": "CAR", "features": ["COVERED"],
    })
    assert created.status_code == 201, created.text
    created_plain = client.post("/slots", headers=make_auth("staff-1", "STAFF"), json={
        "slot_code": "PLAIN-A", "vehicle_type": "CAR", "features": [],
    })
    assert created_plain.status_code == 201, created_plain.text
    created_inactive = client.post("/slots", headers=make_auth("staff-1", "STAFF"), json={
        "slot_code": "INACTIVE-A", "vehicle_type": "CAR", "features": ["COVERED"],
    })
    assert created_inactive.status_code == 201, created_inactive.text
    changed = client.patch("/slots/INACTIVE-A", headers=make_auth("staff-1", "STAFF"), json={
        "operational_status": "INACTIVE",
    })
    assert changed.status_code == 200, changed.text

    start = future_start(90)
    end = start + timedelta(minutes=30)
    covered = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": end.isoformat(),
        "vehicle_type": "CAR", "features": "COVERED",
    })
    assert covered.status_code == 200, covered.text
    covered_codes = {item["slot_code"] for item in covered.json()["slots"]}
    assert "COVERED-A" in covered_codes
    assert "PLAIN-A" not in covered_codes
    assert "INACTIVE-A" not in covered_codes

    all_cars = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": end.isoformat(), "vehicle_type": "CAR",
    })
    assert all_cars.status_code == 200, all_cars.text
    all_codes = {item["slot_code"] for item in all_cars.json()["slots"]}
    assert {"COVERED-A", "PLAIN-A"}.issubset(all_codes)
    assert "INACTIVE-A" not in all_codes


def test_vehicle_registration_normalizes_plate_and_is_idempotent_for_owner(client, helpers):
    first = helpers["create_vehicle"]("customer-1", " ts 09-ab 1234 ")
    assert first["plate_number"] == "TS09AB1234"

    second = client.post("/vehicles", headers=auth("customer-1", "CUSTOMER"), json={
        "plate_number": "TS09AB1234", "vehicle_type": "CAR",
    })
    assert second.status_code in (200, 201), second.text
    assert second.json()["vehicle_id"] == first["vehicle_id"]

    owner_vehicles = client.get("/vehicles", headers=auth("customer-1", "CUSTOMER"))
    other_vehicles = client.get("/vehicles", headers=auth("customer-2", "CUSTOMER"))
    assert owner_vehicles.status_code == 200
    assert any(v["vehicle_id"] == first["vehicle_id"] for v in owner_vehicles.json()["vehicles"])
    assert other_vehicles.status_code == 200
    assert all(v["plate_number"] != "TS09AB1234" for v in other_vehicles.json()["vehicles"])


def test_vehicle_cannot_book_slot_for_different_vehicle_type(client, helpers):
    created = client.post("/slots", headers=auth("staff-1", "STAFF"), json={
        "slot_code": "SUV-ONLY", "vehicle_type": "SUV",
    })
    assert created.status_code == 201, created.text
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234", "CAR")
    start = future_start(90)
    response = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "SUV-ONLY",
        "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=30)).isoformat(),
    })
    assert response.status_code == 409, response.text


def test_hold_rejects_timezone_naive_short_and_reversed_intervals(client, helpers):
    helpers["create_slot"]("VALIDATE-A")
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    start = future_start(90)

    naive = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "VALIDATE-A",
        "start_at": start.replace(tzinfo=None).isoformat(),
        "end_at": (start + timedelta(minutes=30)).replace(tzinfo=None).isoformat(),
    })
    assert naive.status_code == 422

    reversed_interval = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "VALIDATE-A",
        "start_at": start.isoformat(), "end_at": (start - timedelta(minutes=1)).isoformat(),
    })
    assert reversed_interval.status_code == 422

    too_short = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "VALIDATE-A",
        "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=10)).isoformat(),
    })
    assert too_short.status_code == 422


def test_closed_facility_returns_no_availability_and_rejects_new_hold(client, helpers):
    changed = client.patch("/facility", headers=auth("staff-1", "STAFF"), json={"status": "CLOSED"})
    assert changed.status_code == 200, changed.text
    helpers["create_slot"]("CLOSED-A")
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    start = future_start(90)
    end = start + timedelta(minutes=30)

    available = client.get("/availability", headers=auth(), params={
        "start_at": start.isoformat(), "end_at": end.isoformat(), "vehicle_type": "CAR",
    })
    assert available.status_code == 200
    assert available.json()["slots"] == []

    hold = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "CLOSED-A",
        "start_at": start.isoformat(), "end_at": end.isoformat(),
    })
    assert hold.status_code == 409


def test_invalid_facility_timezone_and_hours_are_rejected(client):
    staff = auth("staff-1", "STAFF")
    bad_timezone = client.patch("/facility", headers=staff, json={"timezone": "Not/A_Real_Zone"})
    assert bad_timezone.status_code == 422

    bad_hours = client.patch("/facility", headers=staff, json={
        "operating_hours": {"0": {"open": "18:00", "close": "09:00"}},
    })
    assert bad_hours.status_code == 422


def test_customer_cannot_read_another_users_reservation_or_pay_their_hold(client, helpers):
    helpers["create_slot"]("OWNER-A")
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    start = future_start(90)
    end = start + timedelta(minutes=30)
    hold = client.post("/reservations/hold", headers=auth("customer-1"), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "OWNER-A",
        "start_at": start.isoformat(), "end_at": end.isoformat(),
    })
    assert hold.status_code == 201, hold.text
    reservation_id = hold.json()["reservation_id"]

    listed = client.get("/reservations", headers=auth("customer-2"))
    assert listed.status_code == 200
    assert all(item["reservation_id"] != reservation_id for item in listed.json()["reservations"])

    details = client.get(f"/reservations/{reservation_id}", headers=auth("customer-2"))
    assert details.status_code == 403
    payment = client.post(f"/reservations/{reservation_id}/payment", headers=auth("customer-2"))
    assert payment.status_code == 404


def test_unknown_qr_and_missing_gate_credential_fail_closed(client):
    payload = {
        "qr_token": "not-a-real-token-long-enough-to-pass-schema",
        "observed_plate": "TS09AB1234", "gate_id": "UNKNOWN-ENTRY-GATE",
    }
    no_credential = client.post("/access/entry", json=payload)
    assert no_credential.status_code == 401

    unknown_qr = client.post("/access/entry", headers=device_headers(), json=payload)
    assert unknown_qr.status_code == 401
    assert "QR" in unknown_qr.json()["detail"]


def test_exit_is_denied_before_a_matching_entry_session_exists(client, helpers):
    helpers["create_slot"]("EXIT-NO-SESSION")
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    start = future_start(5)
    end = start + timedelta(minutes=30)
    _hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "EXIT-NO-SESSION", start, end)

    response = client.post("/access/exit", headers=device_headers(), json={
        "qr_token": payment["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "EXIT-NO-SESSION",
    })
    assert response.status_code == 409
    assert "no active parking session" in response.json()["detail"].lower()


def test_successful_payment_does_not_reissue_raw_qr_credential(client, helpers):
    helpers["create_slot"]("QR-ONCE")
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    start = future_start(90)
    end = start + timedelta(minutes=30)
    hold = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "QR-ONCE",
        "start_at": start.isoformat(), "end_at": end.isoformat(),
    })
    assert hold.status_code == 201, hold.text
    reservation_id = hold.json()["reservation_id"]

    first_payment = client.post(f"/reservations/{reservation_id}/payment", headers=auth())
    assert first_payment.status_code == 200, first_payment.text
    assert first_payment.json()["qr_token"]

    retry = client.post(f"/reservations/{reservation_id}/payment", headers=auth())
    assert retry.status_code == 200, retry.text
    assert retry.json()["payment_status"] == "SUCCEEDED"
    assert retry.json()["qr_token"] is None


def test_staff_metrics_and_audit_endpoints_work_for_staff(client, helpers):
    helpers["create_slot"]("METRICS-A")
    helpers["create_vehicle"]("customer-1", "TS09AB1234")
    staff = auth("staff-1", "STAFF")

    metrics = client.get("/staff/metrics", headers=staff)
    assert metrics.status_code == 200, metrics.text
    assert "slot_operational_statuses" in metrics.json()
    assert "reservations_by_status" in metrics.json()
    assert "failed_gate_commands" in metrics.json()

    audit_logs = client.get("/staff/audit-logs", headers=staff)
    assert audit_logs.status_code == 200, audit_logs.text
    event_types = {item["event_type"] for item in audit_logs.json()["logs"]}
    assert "VEHICLE_REGISTERED" in event_types
    assert "SLOT_CREATED" in event_types


def test_notification_feed_is_user_scoped_and_read_endpoint_checks_owner(client, helpers):
    helpers["create_slot"]("NOTIFY-A")
    vehicle = helpers["create_vehicle"]("customer-1", "TS09AB1234")
    start = future_start(90)
    end = start + timedelta(minutes=30)
    _hold, _payment = helpers["hold_and_pay"]("customer-1", vehicle, "NOTIFY-A", start, end)

    own = client.get("/notifications", headers=auth("customer-1"))
    other = client.get("/notifications", headers=auth("customer-2"))
    assert own.status_code == other.status_code == 200
    assert own.json()["notifications"]
    assert other.json()["notifications"] == []

    notification_id = own.json()["notifications"][0]["id"]
    denied = client.post(f"/notifications/{notification_id}/read", headers=auth("customer-2"))
    assert denied.status_code == 404
    marked = client.post(f"/notifications/{notification_id}/read", headers=auth("customer-1"))
    assert marked.status_code == 200
    assert marked.json()["read"] is True


def test_layout_uses_real_slots_and_interval_hold_states(client, helpers):
    helpers['create_slot']('LAY01',price=40)
    helpers['create_slot']('LAY02',price=40)
    vehicle=helpers['create_vehicle'](plate='TS09XY1234')
    start=future_start(5);end=start+timedelta(minutes=30)
    params={'start_at':start.isoformat(),'end_at':end.isoformat(),'vehicle_type':'CAR'}
    before=client.get('/layout',params=params,headers=auth()).json()
    assert {x['slot_code']:x['state'] for x in before['slots']}['LAY01']=='FREE'
    held=client.post('/reservations/hold',headers=auth(),json={'vehicle_id':vehicle['vehicle_id'],'slot_code':'LAY01','start_at':start.isoformat(),'end_at':end.isoformat()})
    assert held.status_code==201,held.text
    rows=client.get('/layout',params=params,headers=auth()).json()['slots']
    states={x['slot_code']:x['state'] for x in rows}
    assert states['LAY01']=='HELD' and states['LAY02']=='FREE'
    assert all('user_ref' not in x and 'reservation_id' not in x for x in rows)
