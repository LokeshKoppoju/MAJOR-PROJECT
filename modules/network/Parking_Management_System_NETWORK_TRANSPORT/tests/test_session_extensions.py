from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier

from app import extensions
from app.database import SessionLocal
from app.models import AuditLog, Notification, Payment, Reservation
from app.services.parking_service import as_utc_naive
from .conftest import auth, device_headers
from .test_full_parking_system import future_start


def _active(client, helpers, *, duration=30, enter=True):
    helpers["create_slot"]("EXT-01", price=40)
    vehicle = helpers["create_vehicle"](plate="TS09AB1234")
    start = future_start()
    end = start + timedelta(minutes=duration)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "EXT-01", start, end)
    if enter:
        response = client.post("/access/entry", headers=device_headers(), json={
            "qr_token": payment["qr_token"], "observed_plate": "TS09AB1234", "gate_id": "ENTRY-1"})
        assert response.status_code == 200, response.text
        assert response.json()["session_status"] == "ACTIVE"
    return hold["reservation_id"], end, payment["qr_token"]


def _post(client, reservation_id, action, payload, user="customer-1"):
    return client.post(f"/reservations/{reservation_id}/extension/{action}", headers=auth(user), json=payload)


def _confirm_body(quote):
    return {key: quote[key] for key in ("previous_end_at", "new_end_at")}


def _allow(monkeypatch, minutes=30):
    monkeypatch.setattr(extensions, "settings", replace(extensions.settings, free_extension_max_minutes=minutes))


def test_no_charge_extension_revalidates_and_is_not_applied_twice(client, helpers, monkeypatch):
    _allow(monkeypatch)
    reservation_id, end, qr = _active(client, helpers)
    response = _post(client, reservation_id, "preview", {"minutes": 10})
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["can_confirm"] and quote["additional_amount"] == 0
    assert _post(client, reservation_id, "confirm", _confirm_body(quote), "other").status_code == 404
    barrier = Barrier(2)
    def confirm(_):
        barrier.wait(timeout=5)
        return _post(client, reservation_id, "confirm", _confirm_body(quote)).status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(confirm, range(2))) == [200, 409]
    with SessionLocal() as db:
        row = db.get(Reservation, reservation_id)
        assert row.end_at == as_utc_naive(end + timedelta(minutes=10))
        assert row.amount_paid == 40
        assert db.query(Payment).filter_by(reservation_id=reservation_id).count() == 1
        assert db.query(AuditLog).filter_by(entity_id=reservation_id, event_type="SESSION_EXTENDED").count() == 1
        assert db.query(Notification).filter_by(reservation_id=reservation_id, event_type="SESSION_EXTENDED").count() == 1
    exited = client.post("/access/exit", headers=device_headers(), json={
        "qr_token": qr, "observed_plate": "TS09AB1234", "gate_id": "EXIT-1"})
    assert exited.status_code == 200, exited.text
    assert exited.json()["session_status"] == "CLOSED"
    assert _post(client, reservation_id, "preview", {"minutes": 5}).status_code == 409


def test_paid_extension_is_quoted_but_never_applied_or_charged(client, helpers, monkeypatch):
    _allow(monkeypatch)
    reservation_id, end, _ = _active(client, helpers, duration=55)
    response = _post(client, reservation_id, "preview", {"minutes": 10})
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["additional_amount"] == 40
    assert not quote["can_confirm"]
    assert _post(client, reservation_id, "confirm", _confirm_body(quote)).status_code == 409
    with SessionLocal() as db:
        assert db.get(Reservation, reservation_id).end_at == as_utc_naive(end)
        assert db.query(Payment).filter_by(reservation_id=reservation_id).count() == 1


def test_conflict_created_after_preview_blocks_confirmation(client, helpers, monkeypatch):
    _allow(monkeypatch)
    reservation_id, end, _ = _active(client, helpers)
    quote = _post(client, reservation_id, "preview", {"minutes": 15}).json()
    assert quote["can_confirm"]
    vehicle = helpers["create_vehicle"](user="customer-2", plate="TS09AB5678")
    new_start = end + timedelta(minutes=8)
    helpers["hold_and_pay"]("customer-2", vehicle, "EXT-01", new_start, new_start + timedelta(minutes=30))
    assert _post(client, reservation_id, "confirm", _confirm_body(quote)).status_code == 409
    with SessionLocal() as db:
        assert db.get(Reservation, reservation_id).end_at == as_utc_naive(end)


def test_facility_policy_and_active_state_are_required(client, helpers, monkeypatch):
    _allow(monkeypatch, 0)
    reservation_id, _, _ = _active(client, helpers)
    quote = _post(client, reservation_id, "preview", {"minutes": 5}).json()
    assert not quote["can_confirm"]
    assert _post(client, reservation_id, "confirm", _confirm_body(quote)).status_code == 409
    _allow(monkeypatch, 3)
    assert not _post(client, reservation_id, "preview", {"minutes": 5}).json()["can_confirm"]
    assert _post(client, reservation_id, "preview", {"minutes": 3}).json()["can_confirm"]
    with SessionLocal() as db:
        db.get(Reservation, reservation_id).session.status = "EXIT_PENDING"
        db.commit()
    assert _post(client, reservation_id, "preview", {"minutes": 1}).status_code == 409
