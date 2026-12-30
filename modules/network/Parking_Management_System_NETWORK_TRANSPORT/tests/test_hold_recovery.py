from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event

from fastapi.testclient import TestClient

from app import main
from app.database import SessionLocal
from app.models import AuditLog, Notification, Reservation
from app.services.parking_service import ParkingError, create_hold, process_time_events, utc_now
from .conftest import device_headers


def _hold(helpers):
    helpers["create_slot"]("RC-01")
    vehicle = helpers["create_vehicle"]()
    start = datetime.now(timezone.utc) + timedelta(hours=1)
    with SessionLocal() as db:
        return create_hold(db, "customer-1", vehicle["vehicle_id"], "RC-01",
                           start, start + timedelta(minutes=45))["reservation_id"]


def test_recovers_corrupt_missing_expiry_before_startup_readiness(client, helpers, monkeypatch):
    reservation_id = _hold(helpers)
    with SessionLocal() as db:
        db.get(Reservation, reservation_id).hold_expires_at = None
        db.commit()
    monkeypatch.setattr(main, "settings", replace(main.settings, app_env="development",
                                                  enable_background_worker=True))
    with TestClient(main.app) as restarted:
        assert restarted.get("/health").status_code == 200
        with SessionLocal() as db:
            assert db.get(Reservation, reservation_id).status == "EXPIRED"
            assert db.query(Notification).filter_by(reservation_id=reservation_id,
                                                    event_type="HOLD_EXPIRED").count() == 1


def test_periodic_worker_reconciles_hold_without_an_availability_request(client, helpers, monkeypatch):
    reservation_id = _hold(helpers)
    processed = Event()

    def pass_and_signal(db):
        result = process_time_events(db)
        if result["expired_holds"]:
            processed.set()
        return result

    monkeypatch.setattr(main, "process_time_events", pass_and_signal)
    monkeypatch.setattr(main, "settings", replace(main.settings, app_env="development",
                                                  enable_background_worker=True,
                                                  worker_interval_seconds=1))
    with TestClient(main.app):
        with SessionLocal() as db:
            db.get(Reservation, reservation_id).hold_expires_at = utc_now()
            db.commit()
        assert processed.wait(timeout=5), "periodic worker did not process the expired hold"
        with SessionLocal() as db:
            assert db.get(Reservation, reservation_id).status == "EXPIRED"


def test_due_hold_transitions_once_and_preserves_failed_payment_history(client, helpers):
    reservation_id = _hold(helpers)
    cutoff = utc_now()
    with SessionLocal() as db:
        row = db.get(Reservation, reservation_id)
        row.hold_expires_at = cutoff
        row.payment_status = "FAILED"
        db.commit()
    barrier = Barrier(2)
    def expire():
        with SessionLocal() as db:
            row = db.get(Reservation, reservation_id)
            barrier.wait(timeout=5)
            result = process_time_events(db, now=cutoff)
            db.refresh(row)
            assert (row.status, row.payment_status) == ("EXPIRED", "FAILED")
            return result["expired_holds"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: expire(), range(2))) == [0, 1]
    with SessionLocal() as db:
        assert db.query(AuditLog).filter_by(entity_id=reservation_id, event_type="HOLD_EXPIRED").count() == 1
        assert db.query(Notification).filter_by(reservation_id=reservation_id,
                                                event_type="HOLD_EXPIRED").count() == 1


def test_concurrent_cross_slot_hold_has_one_winner_for_same_vehicle(client, helpers):
    helpers["create_slot"]("RC-01")
    helpers["create_slot"]("RC-02")
    vehicle = helpers["create_vehicle"]()
    start = datetime.now(timezone.utc) + timedelta(hours=1)
    barrier = Barrier(2)
    def book(slot):
        with SessionLocal() as db:
            barrier.wait(timeout=5)
            try:
                create_hold(db, "customer-1", vehicle["vehicle_id"], slot,
                            start, start + timedelta(minutes=45))
                return 201
            except ParkingError as exc:
                return exc.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(book, ["RC-01", "RC-02"])) == [201, 409]


def test_image_recognition_is_not_available_in_parkflow_by_default(client):
    for route in ("/access/entry/image", "/access/exit/image"):
        assert route not in client.get("/openapi.json").json()["paths"]
        assert client.post(route, headers=device_headers(),
                           files={"image": ("plate.png", b"not used", "image/png")},
                           data={"gate_id": "demo-entry"}).status_code == 404
