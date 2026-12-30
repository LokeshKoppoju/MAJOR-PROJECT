"""Owned active-session extensions against the authoritative facility ledger."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import settings
from .database import get_db
from .models import Facility, ParkingSession, ParkingSlot, Reservation, Vehicle
from .security import Principal, require_roles
from .services.parking_service import (
    BLOCKING_RESERVATION_STATUSES, ParkingError, _chargeable_hours, _lock_for_slot_transaction,
    _lock_write_transaction, _reservation_protected_end, _slot_conflicts,
    _within_operating_hours, as_utc_naive, audit, iso_utc, notify, utc_now,
)

router = APIRouter(tags=["session extensions"])


class ExtensionPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    minutes: int = Field(strict=True, ge=1, le=120)


class ExtensionConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    previous_end_at: datetime
    new_end_at: datetime


def _owned_active(db: Session, reservation_id: str, user_ref: str, *, lock: bool = False):
    query = select(Reservation).where(Reservation.id == reservation_id, Reservation.user_ref == user_ref)
    if lock and db.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    reservation = db.execute(query).scalar_one_or_none()
    if reservation is None:
        raise ParkingError(404, "Reservation not found")
    query = select(ParkingSession).where(ParkingSession.reservation_id == reservation.id)
    if lock and db.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    session = db.execute(query).scalar_one_or_none()
    if (reservation.status != "CONFIRMED" or reservation.payment_status != "SUCCEEDED"
            or session is None or session.status != "ACTIVE" or session.entry_at is None
            or session.exit_at is not None or utc_now() >= reservation.end_at):
        raise ParkingError(409, "Only an active, paid session before its scheduled end can be extended")
    return reservation, session


def _quote(db: Session, reservation: Reservation, end_at: datetime) -> dict:
    current_end = reservation.end_at
    now = utc_now()
    seconds = (end_at - current_end).total_seconds()
    if not 60 <= seconds <= 120 * 60 or seconds % 60:
        raise ParkingError(422, "Extend by a whole number of minutes between 1 and 120")
    if end_at - reservation.start_at > timedelta(hours=24):
        raise ParkingError(422, "Extended reservation cannot exceed 24 hours")
    facility = db.get(Facility, settings.facility_id, populate_existing=True)
    slot = db.get(ParkingSlot, reservation.slot_id, populate_existing=True)
    if (not facility or facility.status != "OPEN" or not slot or slot.operational_status != "ACTIVE"
            or not _within_operating_hours(facility, current_end, end_at)):
        raise ParkingError(409, "Facility, slot or operating hours do not permit this extension")
    buffer = reservation.buffer_minutes_snapshot
    if _slot_conflicts(db, slot, current_end, end_at, exclude_reservation_id=reservation.id, now=now,
                       candidate_buffer_minutes=buffer):
        raise ParkingError(409, "The slot is unavailable for the requested extension and protected buffer")
    end_protected = end_at + timedelta(minutes=buffer)
    for other in db.execute(select(Reservation).where(
        Reservation.vehicle_id == reservation.vehicle_id,
        Reservation.id != reservation.id,
        Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
        Reservation.start_at < end_protected,
    )).scalars():
        if other.status == "HELD" and (other.hold_expires_at is None or other.hold_expires_at <= now):
            continue
        if _reservation_protected_end(other) > current_end:
            raise ParkingError(409, "The vehicle has another overlapping reservation")
    rate = Decimal(str(reservation.price_per_hour_snapshot))
    if not rate.is_finite() or rate < 0:
        raise ParkingError(409, "The reservation has an invalid recorded rate")
    money = Decimal("0.01")
    proposed = (rate * _chargeable_hours(reservation.start_at, end_at)).quantize(money, rounding=ROUND_HALF_UP)
    original = (rate * _chargeable_hours(reservation.start_at, current_end)).quantize(money, rounding=ROUND_HALF_UP)
    additional = proposed - original
    limit = settings.free_extension_max_minutes
    reason = None
    if limit == 0:
        reason = "This facility has not enabled no-charge extensions"
    elif seconds > limit * 60:
        reason = f"This facility allows at most {limit} minutes per extension"
    elif additional != 0:
        reason = "Additional payment is required; paid extensions are not available"
    return {"reservation_id": reservation.id, "previous_end_at": iso_utc(current_end),
            "new_end_at": iso_utc(end_at), "additional_amount": float(additional), "currency": "INR",
            "can_confirm": reason is None, "reason": reason}


@router.post("/reservations/{reservation_id}/extension/preview")
def preview(reservation_id: str, body: ExtensionPreview,
            principal: Principal = Depends(require_roles("CUSTOMER")), db: Session = Depends(get_db)):
    reservation, _ = _owned_active(db, reservation_id, principal.subject)
    return _quote(db, reservation, reservation.end_at + timedelta(minutes=body.minutes))


@router.post("/reservations/{reservation_id}/extension/confirm")
def confirm(reservation_id: str, body: ExtensionConfirmation,
            principal: Principal = Depends(require_roles("CUSTOMER")), db: Session = Depends(get_db)):
    previous_end = as_utc_naive(body.previous_end_at)
    new_end = as_utc_naive(body.new_end_at)
    _lock_write_transaction(db)
    reservation, session = _owned_active(db, reservation_id, principal.subject, lock=True)
    if reservation.end_at != previous_end:
        raise ParkingError(409, "The session end changed; get a new extension quote")
    if db.get_bind().dialect.name != "sqlite":
        # SQLite holds its write lock from the first read; server databases use
        # the same slot/vehicle row locks as reservation creation.
        _lock_for_slot_transaction(db, db.get(ParkingSlot, reservation.slot_id),
                                   db.get(Vehicle, reservation.vehicle_id))
    quote = _quote(db, reservation, new_end)
    if not quote["can_confirm"]:
        raise ParkingError(409, quote["reason"])
    if utc_now() >= reservation.end_at:
        raise ParkingError(409, "The booking reached its scheduled end; no extension was applied")
    reservation.end_at = new_end
    reservation.updated_at = utc_now()
    session.updated_at = reservation.updated_at
    audit(db, "CUSTOMER", principal.subject, "SESSION_EXTENDED", "reservation", reservation.id,
          {"previous_end_at": quote["previous_end_at"], "new_end_at": quote["new_end_at"], "additional_amount": 0})
    notify(db, principal.subject, "SESSION_EXTENDED",
           f"Parking for {reservation.reservation_code} was extended without an additional charge.", reservation.id)
    db.commit()
    return {**quote, "status": "EXTENDED"}
