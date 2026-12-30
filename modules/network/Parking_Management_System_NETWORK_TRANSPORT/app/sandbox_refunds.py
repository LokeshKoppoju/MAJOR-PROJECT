"""Customer cancellation with explicit sandbox or provider-backed refund states.

The cancellation intent is committed before a provider request. An uncertain
provider outcome is retained as PENDING and can only be reconciled with the
same idempotency key; ParkFlow never manufactures a successful refund result.
"""
from __future__ import annotations

import hashlib
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import adapters
from .config import settings
from .models import ParkingSession, Payment, PaymentLink, Reservation
from .services.parking_service import ParkingError, _lock_write_transaction, audit, notify, utc_now

SANDBOX_REFUND = "SANDBOX_REFUND"
REFUND = SANDBOX_REFUND  # backwards-compatible name used by the earlier sandbox ledger
PROVIDER_REFUND = "PROVIDER_REFUND"


def amount_minor(value):
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result < 0:
            raise ValueError
        return int((result * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    except (ValueError, TypeError, InvalidOperation, OverflowError):
        raise ParkingError(409, "Booking has an inconsistent payment ledger") from None


def _booking_capture(db: Session, reservation_id: str):
    rows = db.execute(
        select(Payment, PaymentLink)
        .join(PaymentLink, PaymentLink.payment_id == Payment.id)
        .where(Payment.reservation_id == reservation_id, Payment.purpose == "BOOKING",
               Payment.status == "SUCCEEDED")
    ).all()
    return rows


def _base_cancellation_allowed(reservation, now, has_session, succeeded_bookings):
    if has_session or now >= reservation.start_at:
        return False, "A paid booking can only be cancelled before its scheduled start and before attempting entry"
    if reservation.payment_status != "SUCCEEDED":
        return False, "No verified booking payment was found"
    if len(succeeded_bookings) != 1:
        return False, "The booking payment requires manual review"
    payment = succeeded_bookings[0]
    if amount_minor(payment.amount) != amount_minor(reservation.amount_paid):
        return False, "The booking payment requires manual review"
    return True, ""


def _sandbox_allowed(reservation, now, has_session, succeeded_bookings):
    if not settings.enable_sandbox_refunds:
        return False, "Paid booking cancellation requires staff review; sandbox refunds are disabled"
    allowed, reason = _base_cancellation_allowed(reservation, now, has_session, succeeded_bookings)
    if not allowed:
        return False, reason
    payment = succeeded_bookings[0]
    if not payment.provider_reference or not payment.provider_reference.startswith("MOCK-"):
        return False, "The booking payment requires manual review"
    return True, ""


def _provider_allowed(reservation, now, has_session, capture_rows):
    allowed, reason = _base_cancellation_allowed(
        reservation, now, has_session, [row[0] for row in capture_rows]
    )
    if not allowed:
        return False, reason
    if len(capture_rows) != 1:
        return False, "The booking payment requires manual review"
    _payment, link = capture_rows[0]
    if not isinstance(link.provider_payment_id, str) or not link.provider_payment_id.startswith("pay_"):
        return False, "The payment provider has not supplied a verified captured payment ID"
    return True, ""


def _owned(db, reservation_id, actor, lock=False):
    query = select(Reservation).where(Reservation.id == reservation_id, Reservation.user_ref == actor)
    if lock and db.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    reservation = db.execute(query).scalar_one_or_none()
    if not reservation:
        raise ParkingError(404, "Booking not found")
    return reservation


def _policy(db, reservation, now):
    if reservation.status == "HELD":
        can_cancel = (reservation.hold_expires_at is not None and reservation.hold_expires_at > now
                      and amount_minor(reservation.amount_paid) == 0)
        return can_cancel, "The unpaid hold is no longer available for cancellation", 0, "UNPAID_HOLD"
    if reservation.status != "CONFIRMED":
        return False, "This booking is not eligible for cancellation", 0, "UNAVAILABLE"
    has_session = db.execute(select(ParkingSession.id).where(
        ParkingSession.reservation_id == reservation.id)).scalar_one_or_none() is not None
    captures = list(db.execute(select(Payment).where(
        Payment.reservation_id == reservation.id, Payment.purpose == "BOOKING",
        Payment.status == "SUCCEEDED")).scalars())
    if settings.payment_mode == "mock":
        allowed, reason = _sandbox_allowed(reservation, now, has_session, captures)
        return allowed, reason, amount_minor(reservation.amount_paid) if allowed else 0, SANDBOX_REFUND
    capture_rows = _booking_capture(db, reservation.id)
    allowed, reason = _provider_allowed(reservation, now, has_session, capture_rows)
    return allowed, reason, amount_minor(reservation.amount_paid) if allowed else 0, PROVIDER_REFUND


def _reply(reservation, refund, payment_mode):
    if refund is None:
        status = "NOT_APPLICABLE"
        due = False
        amount = 0
    elif payment_mode == "SANDBOX":
        status = "SIMULATED_REFUND_RECORDED" if refund.status == "SUCCEEDED" else "SANDBOX_REFUND_RECORDED"
        due = False
        amount = amount_minor(refund.amount)
    else:
        status = {"SUCCEEDED": "PROVIDER_REFUND_PROCESSED", "PENDING": "PROVIDER_REFUND_PENDING",
                  "FAILED": "PROVIDER_REFUND_FAILED"}.get(refund.status, "PROVIDER_REFUND_PENDING")
        due = refund.status != "SUCCEEDED"
        amount = amount_minor(refund.amount)
    return dict(reservation_id=reservation.id, status="CANCELLED", refund_due=due,
                refund_status=status, refund_amount_minor=amount, currency="INR",
                payment_mode=payment_mode,
                refund_reference=refund.provider_reference if payment_mode == "RAZORPAY" and refund else None,
                reconciliation_required=bool(refund and refund.failure_reason and payment_mode == "RAZORPAY"))


def preview(db: Session, reservation_id: str, actor: str):
    reservation = _owned(db, reservation_id, actor)
    allowed, reason, amount, kind = _policy(db, reservation, utc_now())
    mode = "RAZORPAY" if kind == PROVIDER_REFUND else "NONE" if kind == "UNPAID_HOLD" else "SANDBOX"
    return dict(can_cancel=allowed, reason=None if allowed else reason, cancellation_type=kind,
                refund_amount_minor=amount, currency="INR", payment_mode=mode)


def _provider_key(idempotency_key: str) -> str:
    # Razorpay X-Refund-Idempotency: 10-36 characters from this safe alphabet.
    return "pfref_" + hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]


def _provider_result_matches(body: dict, payment_id: str, amount: int) -> bool:
    return (isinstance(body, dict) and body.get("payment_id") == payment_id
            and int(body.get("amount", -1)) == amount
            and str(body.get("currency", "INR")).upper() == "INR"
            and isinstance(body.get("id"), str) and body["id"].startswith("rfnd_"))


def _apply_provider_result(db, reservation, refund, provider_payment_id, body):
    expected_amount = amount_minor(refund.amount)
    if not _provider_result_matches(body, provider_payment_id, expected_amount):
        refund.status = "PENDING"
        refund.failure_reason = "REFUND_PROVIDER_RESPONSE_UNVERIFIED"
        reservation.payment_status = "REFUND_PENDING"
        return
    state = str(body.get("status", "")).lower()
    refund.provider_reference = body["id"]
    if state == "processed":
        refund.status = "SUCCEEDED"
        refund.failure_reason = None
        reservation.payment_status = "REFUNDED"
    elif state in {"pending", "processing"}:
        refund.status = "PENDING"
        refund.failure_reason = "REFUND_PROVIDER_PENDING"
        reservation.payment_status = "REFUND_PENDING"
    elif state == "failed":
        refund.status = "FAILED"
        refund.failure_reason = "REFUND_PROVIDER_FAILED"
        reservation.payment_status = "REFUND_FAILED"
    else:
        refund.status = "PENDING"
        refund.failure_reason = "REFUND_PROVIDER_STATUS_UNRECOGNIZED"
        reservation.payment_status = "REFUND_PENDING"


def _provider_capture_for_reservation(db, reservation_id):
    rows = _booking_capture(db, reservation_id)
    if len(rows) != 1:
        raise ParkingError(409, "The booking payment requires manual reconciliation")
    payment, link = rows[0]
    if not link.provider_payment_id:
        raise ParkingError(409, "Verified provider payment ID is unavailable")
    return payment, link


def _start_provider_refund(db: Session, reservation: Reservation, refund: Payment):
    """Call Razorpay only after a durable local refund intent has been committed."""
    key = _provider_key(refund.idempotency_key)
    provider_payment_id = None
    try:
        _payment, link = _provider_capture_for_reservation(db, reservation.id)
        provider_payment_id = link.provider_payment_id
        body = adapters.payment_provider.refund(payment_id=provider_payment_id,
            amount_minor=amount_minor(refund.amount), idempotency_key=key)
        _apply_provider_result(db, reservation, refund, provider_payment_id, body)
    except httpx.HTTPStatusError as exc:
        # A definite 4xx (except conflict/rate-limit/timeout) means the provider
        # rejected this refund. 5xx/408/409/429 can have an ambiguous outcome.
        status = exc.response.status_code
        if 400 <= status < 500 and status not in {408, 409, 429}:
            refund.status = "FAILED"
            refund.failure_reason = f"REFUND_PROVIDER_REJECTED_{status}"
            reservation.payment_status = "REFUND_FAILED"
        else:
            refund.status = "PENDING"
            refund.failure_reason = "REFUND_OUTCOME_UNCERTAIN"
            reservation.payment_status = "REFUND_PENDING"
    except Exception as exc:
        refund.status = "PENDING"
        refund.failure_reason = f"REFUND_OUTCOME_UNCERTAIN:{exc.__class__.__name__}"
        reservation.payment_status = "REFUND_PENDING"
    refund.updated_at = utc_now()
    reservation.updated_at = utc_now()
    audit(db, "SYSTEM", "razorpay", "PROVIDER_REFUND_RECONCILED" if refund.status != "PENDING"
          else "PROVIDER_REFUND_PENDING", "reservation", reservation.id,
          {"refund_status": refund.status, "provider_reference": refund.provider_reference})
    message = ("Your refund has been processed by the payment provider." if refund.status == "SUCCEEDED"
               else "Your booking is cancelled. The refund is not yet confirmed; support will reconcile its status."
               if refund.status == "PENDING" else
               "Your booking is cancelled, but the payment provider rejected the refund. Please contact support.")
    notify(db, reservation.user_ref, "REFUND_STATUS", message, reservation.id)
    db.commit()
    return _reply(reservation, refund, "RAZORPAY")


def cancel(db: Session, reservation_id: str, actor: str):
    try:
        _lock_write_transaction(db)
        reservation = _owned(db, reservation_id, actor, lock=True)
        key = ("sandbox-refund:" if settings.payment_mode == "mock" else "provider-refund:") + reservation.id
        prior = db.execute(select(Payment).where(Payment.idempotency_key == key)).scalar_one_or_none()
        if reservation.status == "CANCELLED":
            if prior is not None:
                mode = "SANDBOX" if prior.purpose == SANDBOX_REFUND else "RAZORPAY"
                return _reply(reservation, prior, mode)
            raise ParkingError(409, "Booking already cancelled")
        now = utc_now()
        allowed, reason, amount, kind = _policy(db, reservation, now)
        if not allowed:
            raise ParkingError(409, reason)
        refund = None
        if kind == SANDBOX_REFUND:
            refund = Payment(reservation_id=reservation.id, idempotency_key=key, purpose=SANDBOX_REFUND,
                             amount=amount/100, status="SUCCEEDED",
                             provider_reference="SIM-REFUND-"+hashlib.sha256(key.encode()).hexdigest()[:20],
                             created_at=now, updated_at=now)
            db.add(refund)
            reservation.payment_status = "SANDBOX_REFUNDED"
        elif kind == PROVIDER_REFUND:
            refund = Payment(reservation_id=reservation.id, idempotency_key=key, purpose=PROVIDER_REFUND,
                             amount=amount/100, status="PENDING", failure_reason="REFUND_INTENT_RECORDED",
                             created_at=now, updated_at=now)
            db.add(refund)
            reservation.payment_status = "REFUND_PENDING"
        reservation.status = "CANCELLED"
        reservation.qr_token_hash = None
        reservation.updated_at = now
        audit(db, "CUSTOMER", actor, "PROVIDER_REFUND_REQUESTED" if kind == PROVIDER_REFUND else
              "SANDBOX_PAID_BOOKING_CANCELLED" if refund is not None else "UNPAID_HOLD_CANCELLED",
              "reservation", reservation.id, {"refund_amount_minor": amount,
              "payment_mode": "RAZORPAY" if kind == PROVIDER_REFUND else "SANDBOX"})
        if kind == "UNPAID_HOLD":
            notify(db, actor, "BOOKING_CANCELLED",
                   f"Unpaid hold {reservation.reservation_code} cancelled. No payment was captured and no refund is due.",
                   reservation.id)
            db.commit()
            return _reply(reservation, None, "NONE")
        if kind == SANDBOX_REFUND:
            notify(db, actor, "BOOKING_CANCELLED",
                   f"Booking {reservation.reservation_code} cancelled. A simulated refund was recorded; no real money moved.",
                   reservation.id)
            db.commit()
            return _reply(reservation, refund, "SANDBOX")
        notify(db, actor, "BOOKING_CANCELLED",
               f"Booking {reservation.reservation_code} cancelled. Its provider refund is being verified.",
               reservation.id)
        db.commit()  # durable intent before the external side effect
        return _start_provider_refund(db, reservation, refund)
    except BaseException:
        db.rollback()
        raise


def reconcile_provider_refund(db: Session, reservation_id: str):
    """Staff-only reconciliation. Uncertain creates reuse the exact idempotency key."""
    reservation = db.get(Reservation, reservation_id)
    if not reservation:
        raise ParkingError(404, "Booking not found")
    if reservation.status != "CANCELLED":
        raise ParkingError(409, "Only cancelled bookings can have a refund reconciled")
    refund = db.execute(select(Payment).where(
        Payment.reservation_id == reservation.id, Payment.purpose == PROVIDER_REFUND)).scalar_one_or_none()
    if not refund:
        raise ParkingError(404, "Provider refund intent not found")
    if refund.status == "SUCCEEDED":
        return _reply(reservation, refund, "RAZORPAY")
    _capture, link = _provider_capture_for_reservation(db, reservation.id)
    try:
        if refund.provider_reference:
            body = adapters.payment_provider.fetch_refund(payment_id=link.provider_payment_id,
                                                          refund_id=refund.provider_reference)
        else:
            body = adapters.payment_provider.refund(payment_id=link.provider_payment_id,
                amount_minor=amount_minor(refund.amount), idempotency_key=_provider_key(refund.idempotency_key))
        _apply_provider_result(db, reservation, refund, link.provider_payment_id, body)
    except Exception as exc:
        refund.status = "PENDING"
        refund.failure_reason = f"REFUND_RECONCILIATION_UNAVAILABLE:{exc.__class__.__name__}"
        reservation.payment_status = "REFUND_PENDING"
    refund.updated_at = reservation.updated_at = utc_now()
    audit(db, "STAFF", "refund-reconciliation", "PROVIDER_REFUND_RECONCILIATION_ATTEMPT",
          "reservation", reservation.id, {"refund_status": refund.status})
    db.commit()
    return _reply(reservation, refund, "RAZORPAY")
