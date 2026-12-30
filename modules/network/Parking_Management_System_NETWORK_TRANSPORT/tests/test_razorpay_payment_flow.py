from __future__ import annotations

import hashlib
import hmac

from app import adapters
from app.main import app
from app.database import SessionLocal
from app.models import Payment, PaymentLink, Reservation
from app.services.parking_service import seed_facility
from .conftest import auth


class FakeRazorpay:
    def __init__(self):
        self.create_calls = 0
        self.fetch_calls = 0
        self.remote = {}

    def create_payment_link(self, *, amount_minor, reference_id, description, expire_by):
        self.create_calls += 1
        return {"id": "plink_test_123", "short_url": "https://rzp.io/i/test123",
                "amount": amount_minor, "currency": "INR", "status": "created",
                "reference_id": reference_id}

    def fetch_payment_link(self, link_id):
        self.fetch_calls += 1
        assert link_id == "plink_test_123"
        return dict(self.remote)

    def verify_webhook_signature(self, body, signature):
        return signature == "valid-test-signature"


def _prepare_booking(client, helpers):
    vehicle = helpers["create_vehicle"]()
    helpers["create_slot"]("RZP-01", price=65)
    from datetime import datetime, timedelta, timezone
    start = datetime.now(timezone.utc) + timedelta(minutes=30)
    end = start + timedelta(hours=1)
    response = client.post("/reservations/hold", headers=auth(), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": "RZP-01",
        "start_at": start.isoformat(), "end_at": end.isoformat(),
    })
    assert response.status_code == 201, response.text
    return response.json()


def test_real_provider_payment_waits_for_server_side_verification(client, helpers, monkeypatch):
    fake = FakeRazorpay()
    monkeypatch.setattr(adapters, "payment_provider", fake)
    hold = _prepare_booking(client, helpers)
    rid = hold["reservation_id"]

    first = client.post(f"/reservations/{rid}/payment", headers=auth())
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["payment_status"] == "PENDING"
    assert body["checkout_url"] == "https://rzp.io/i/test123"
    assert body.get("qr_token") is None
    assert body["reservation"]["status"] == "HELD"

    replay = client.post(f"/reservations/{rid}/payment", headers=auth())
    assert replay.status_code == 200, replay.text
    assert replay.json()["checkout_url"] == body["checkout_url"]
    assert replay.json().get("idempotent_replay") is True
    assert fake.create_calls == 1

    with SessionLocal() as db:
        payment = db.query(Payment).filter(Payment.reservation_id == rid).one()
        link = db.query(PaymentLink).filter(PaymentLink.payment_id == payment.id).one()
        expected = int(round(payment.amount * 100))
        reference_id = link.reference_id

    fake.remote = {"id": "plink_test_123", "reference_id": reference_id,
                   "amount": expected, "amount_paid": expected, "currency": "INR",
                   "status": "paid", "payments": [{"payment_id": "pay_test_456"}]}
    checked = client.get(f"/reservations/{rid}/payment-status", headers=auth())
    assert checked.status_code == 200, checked.text
    verified = checked.json()
    assert verified["payment_status"] == "SUCCEEDED"
    assert verified["reservation"]["status"] == "CONFIRMED"
    assert isinstance(verified.get("qr_token"), str) and verified["qr_token"]

    second_check = client.get(f"/reservations/{rid}/payment-status", headers=auth())
    assert second_check.status_code == 200
    assert second_check.json().get("qr_token") is None


def test_paid_provider_amount_mismatch_never_confirms_booking(client, helpers, monkeypatch):
    fake = FakeRazorpay()
    monkeypatch.setattr(adapters, "payment_provider", fake)
    hold = _prepare_booking(client, helpers)
    rid = hold["reservation_id"]
    started = client.post(f"/reservations/{rid}/payment", headers=auth())
    assert started.status_code == 200
    with SessionLocal() as db:
        payment = db.query(Payment).filter(Payment.reservation_id == rid).one()
        link = db.query(PaymentLink).filter(PaymentLink.payment_id == payment.id).one()
        expected = int(round(payment.amount * 100))
        reference_id = link.reference_id
    fake.remote = {"id": "plink_test_123", "reference_id": reference_id,
                   "amount": expected, "amount_paid": expected - 100, "currency": "INR", "status": "paid"}
    response = client.get(f"/reservations/{rid}/payment-status", headers=auth())
    assert response.status_code == 200
    assert response.json()["payment_status"] == "PENDING"
    assert response.json()["reservation"]["status"] == "HELD"


def test_webhook_signature_and_event_id_are_required_and_deduplicated(client, monkeypatch):
    fake = FakeRazorpay()
    monkeypatch.setattr(adapters, "payment_provider", fake)
    body = b'{"event":"payment_link.paid","payload":{"payment_link":{"entity":{"id":"plink_test_123"}}}}'
    bad = client.post("/payments/razorpay/webhook", content=body,
        headers={"X-Razorpay-Signature": "bad", "x-razorpay-event-id": "evt-test-1"})
    assert bad.status_code == 401
    good_headers = {"X-Razorpay-Signature": "valid-test-signature", "x-razorpay-event-id": "evt-test-1"}
    first = client.post("/payments/razorpay/webhook", content=body, headers=good_headers)
    assert first.status_code == 200, first.text
    replay = client.post("/payments/razorpay/webhook", content=body, headers=good_headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["duplicate"] is True


def test_exit_adjustment_uses_verified_payment_link_before_opening_gate(client, helpers, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from app.models import ParkingSession
    from .conftest import device_headers

    helpers["create_slot"]("RZP-EXIT-01", price=65)
    vehicle = helpers["create_vehicle"](plate="TS09EX1234")
    start = datetime.now(timezone.utc) + timedelta(minutes=5)
    end = start + timedelta(hours=1)
    hold, payment = helpers["hold_and_pay"]("customer-1", vehicle, "RZP-EXIT-01", start, end)
    qr = payment["qr_token"]
    entered = client.post("/access/entry", headers=device_headers(), json={
        "qr_token": qr, "observed_plate": "TS09EX1234", "gate_id": "ENTRY-EXIT-RZP"})
    assert entered.status_code == 200, entered.text
    with SessionLocal() as db:
        reservation = db.query(Reservation).filter_by(id=hold["reservation_id"]).one()
        session = db.query(ParkingSession).filter_by(reservation_id=reservation.id).one()
        session.entry_at = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(hours=2)
        db.commit()

    fake = FakeRazorpay()
    monkeypatch.setattr(adapters, "payment_provider", fake)
    exit_body = {"qr_token": qr, "observed_plate": "TS09EX1234", "gate_id": "EXIT-RZP"}
    pending = client.post("/access/exit", headers=device_headers(), json=exit_body)
    assert pending.status_code == 200, pending.text
    pending_body = pending.json()
    assert pending_body["status"] == "PAYMENT_REQUIRED"
    assert pending_body["payment_status"] == "PENDING"
    assert pending_body["checkout_url"].startswith("https://")
    assert "gate_command" not in pending_body
    assert fake.create_calls == 1

    with SessionLocal() as db:
        pending_row = db.query(Payment).filter(
            Payment.reservation_id == hold["reservation_id"],
            Payment.purpose == "EXIT_ADJUSTMENT").one()
        pending_link = db.query(PaymentLink).filter_by(payment_id=pending_row.id).one()
        pending_expected = int(round(pending_row.amount * 100))
        pending_reference = pending_link.reference_id
    fake.remote = {"id": "plink_test_123", "reference_id": pending_reference,
                   "amount": pending_expected, "amount_paid": 0, "currency": "INR",
                   "status": "created"}
    replay = client.post("/access/exit", headers=device_headers(), json=exit_body)
    assert replay.status_code == 200, replay.text
    assert replay.json()["checkout_url"] == pending_body["checkout_url"]
    assert fake.create_calls == 1

    with SessionLocal() as db:
        payment_row = db.query(Payment).filter(
            Payment.reservation_id == hold["reservation_id"],
            Payment.purpose == "EXIT_ADJUSTMENT").one()
        link = db.query(PaymentLink).filter_by(payment_id=payment_row.id).one()
        expected = int(round(payment_row.amount * 100))
        reference_id = link.reference_id
    fake.remote = {"id": "plink_test_123", "reference_id": reference_id,
                   "amount": expected, "amount_paid": expected, "currency": "INR",
                   "status": "paid", "payments": [{"payment_id": "pay_exit_123"}]}
    exited = client.post("/access/exit", headers=device_headers(), json=exit_body)
    assert exited.status_code == 200, exited.text
    assert exited.json()["status"] == "EXIT_AUTHORIZED"
    assert exited.json()["session_status"] == "CLOSED"
    assert fake.fetch_calls >= 1


class FakeRefundProvider(FakeRazorpay):
    def __init__(self, result=None, fail_first=False):
        super().__init__()
        self.result = result or {"id": "rfnd_test_123", "entity": "refund", "payment_id": "pay_test_456",
                                "amount": 6500, "currency": "INR", "status": "processed"}
        self.fail_first = fail_first
        self.refund_calls = []
        self.fetch_refund_calls = []

    def refund(self, *, payment_id, amount_minor, idempotency_key):
        self.refund_calls.append((payment_id, amount_minor, idempotency_key))
        if self.fail_first and len(self.refund_calls) == 1:
            import httpx
            raise httpx.ReadTimeout("provider response timed out")
        return {**self.result, "payment_id": payment_id, "amount": amount_minor}

    def fetch_refund(self, *, payment_id, refund_id):
        self.fetch_refund_calls.append((payment_id, refund_id))
        return {**self.result, "payment_id": payment_id, "id": refund_id}


def test_razorpay_paid_cancellation_uses_verified_capture_and_provider_refund(client, helpers, monkeypatch):
    from dataclasses import replace
    from app import sandbox_refunds
    monkeypatch.setattr(sandbox_refunds, "settings", replace(sandbox_refunds.settings,
                        payment_mode="razorpay", enable_sandbox_refunds=False))
    fake = FakeRefundProvider()
    monkeypatch.setattr(adapters, "payment_provider", fake)
    rid, _ = paid_fixture_for_provider(client, helpers)

    headers = auth("refundable-customer")
    quote = client.get(f"/reservations/{rid}/cancel/preview", headers=headers).json()
    assert quote["can_cancel"] is True
    assert quote["cancellation_type"] == "PROVIDER_REFUND"
    assert quote["payment_mode"] == "RAZORPAY"
    result = client.post(f"/reservations/{rid}/cancel", headers=headers)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["status"] == "CANCELLED"
    assert body["refund_status"] == "PROVIDER_REFUND_PROCESSED"
    assert body["refund_due"] is False
    assert len(fake.refund_calls) == 1
    assert len(fake.refund_calls[0][2]) == 30
    with SessionLocal() as db:
        reservation = db.get(Reservation, rid)
        refund = db.query(Payment).filter(Payment.reservation_id == rid,
                        Payment.purpose == "PROVIDER_REFUND").one()
        assert reservation.payment_status == "REFUNDED"
        assert reservation.qr_token_hash is None
        assert refund.status == "SUCCEEDED"
        assert refund.provider_reference == "rfnd_test_123"


def paid_fixture_for_provider(client, helpers):
    """Seed a provider-verified captured booking ledger without real credentials."""
    from datetime import datetime, timedelta, timezone
    from app.models import Payment, PaymentLink, Reservation
    slot = helpers["create_slot"]("RZP-REFUND-01", price=65)
    vehicle = helpers["create_vehicle"]("refundable-customer", "TS07RF5678")
    start = datetime.now(timezone.utc) + timedelta(hours=2)
    created = client.post("/reservations/hold", headers=auth("refundable-customer"), json={
        "vehicle_id": vehicle["vehicle_id"], "slot_code": slot["slot_code"],
        "start_at": start.isoformat(), "end_at": (start + timedelta(hours=1)).isoformat(),
    })
    assert created.status_code == 201, created.text
    rid = created.json()["reservation_id"]
    with SessionLocal() as db:
        reservation = db.get(Reservation, rid)
        payment = Payment(reservation_id=rid, idempotency_key="fixture-provider-capture:" + rid,
                          purpose="BOOKING", amount=reservation.scheduled_amount, status="SUCCEEDED",
                          provider_reference="plink_provider_test")
        db.add(payment)
        db.flush()
        db.add(PaymentLink(payment_id=payment.id, provider_link_id="fixture-link-" + rid,
                           reference_id="fixture-ref-" + rid, checkout_url="https://rzp.io/i/test",
                           provider_status="paid", provider_payment_id="pay_test_456"))
        reservation.status = "CONFIRMED"
        reservation.payment_status = "SUCCEEDED"
        reservation.amount_paid = reservation.scheduled_amount
        db.commit()
    return rid, None


def test_razorpay_refund_timeout_stays_pending_and_reconciliation_reuses_key(client, helpers, monkeypatch):
    from dataclasses import replace
    from app import sandbox_refunds
    monkeypatch.setattr(sandbox_refunds, "settings", replace(sandbox_refunds.settings,
                        payment_mode="razorpay", enable_sandbox_refunds=False))
    fake = FakeRefundProvider(fail_first=True)
    monkeypatch.setattr(adapters, "payment_provider", fake)
    rid, _ = paid_fixture_for_provider(client, helpers)

    cancelled = client.post(f"/reservations/{rid}/cancel", headers=auth("refundable-customer"))
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["refund_status"] == "PROVIDER_REFUND_PENDING"
    assert cancelled.json()["reconciliation_required"] is True
    with SessionLocal() as db:
        refund = db.query(Payment).filter(Payment.reservation_id == rid,
                       Payment.purpose == "PROVIDER_REFUND").one()
        assert refund.status == "PENDING"
        assert db.get(Reservation, rid).payment_status == "REFUND_PENDING"
    assert client.post(f"/reservations/{rid}/refund/reconcile", headers=auth("staff-1", "STAFF")).status_code == 200
    assert len(fake.refund_calls) == 2
    assert fake.refund_calls[0][2] == fake.refund_calls[1][2]
    with SessionLocal() as db:
        assert db.query(Payment).filter(Payment.reservation_id == rid,
                       Payment.purpose == "PROVIDER_REFUND").one().status == "SUCCEEDED"


def test_customer_cannot_reconcile_provider_refund(client, helpers, monkeypatch):
    from dataclasses import replace
    from app import sandbox_refunds
    monkeypatch.setattr(sandbox_refunds, "settings", replace(sandbox_refunds.settings,
                        payment_mode="razorpay", enable_sandbox_refunds=False))
    fake = FakeRefundProvider()
    monkeypatch.setattr(adapters, "payment_provider", fake)
    rid, _ = paid_fixture_for_provider(client, helpers)
    client.post(f"/reservations/{rid}/cancel", headers=auth("refundable-customer")).raise_for_status()
    assert client.post(f"/reservations/{rid}/refund/reconcile", headers=auth("refundable-customer")).status_code == 403
