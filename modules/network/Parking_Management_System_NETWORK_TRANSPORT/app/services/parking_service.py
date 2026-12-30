from __future__ import annotations

import hashlib
import math
from ..money import paisa
import secrets
import uuid
from datetime import datetime, timedelta, timezone, time as datetime_time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException
from sqlalchemy import case, or_, select, text, update
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, joinedload

from .. import adapters
from ..config import settings
from ..models import (
    AssignmentHistory, AuditLog, Facility, GateCommand, Notification,
    OperationalAlert, ParkingSession, ParkingSlot, Payment, PaymentLink, Reservation, Vehicle,
)

BLOCKING_RESERVATION_STATUSES = {"HELD", "CONFIRMED", "REASSIGNMENT_PENDING"}
ACTIVE_SESSION_STATUSES = {"ENTRY_PENDING", "ACTIVE", "OVERSTAY", "EXIT_PENDING"}


class ParkingError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def as_utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ParkingError(422, "Datetime must include a timezone offset")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_plate(value: str) -> str:
    result = "".join(ch for ch in value.upper().strip() if ch.isalnum())
    if not 4 <= len(result) <= 20:
        raise ParkingError(422, "Vehicle plate must contain 4–20 letters/digits")
    return result


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def make_default_hours() -> dict[str, dict[str, str]]:
    return {str(day): {"open": "00:00", "close": "24:00"} for day in range(7)}


def seed_facility(db: Session) -> Facility:
    facility = db.get(Facility, settings.facility_id)
    if facility:
        return facility
    facility = Facility(
        id=settings.facility_id,
        name=settings.facility_name,
        address=settings.facility_address,
        latitude=settings.facility_latitude,
        longitude=settings.facility_longitude,
        timezone=settings.timezone,
        status="OPEN",
        operating_hours=make_default_hours(),
        base_price_per_hour=settings.base_price_per_hour,
        buffer_minutes_le_30=settings.buffer_minutes_le_30,
        buffer_minutes_31_to_60=settings.buffer_minutes_31_to_60,
        buffer_minutes_over_60=settings.buffer_minutes_over_60,
    )
    db.add(facility)
    db.commit()
    db.refresh(facility)
    return facility


def audit(db: Session, actor_type: str, actor_ref: str, event_type: str,
          entity_type: str, entity_id: str | int, details: dict | None = None) -> None:
    db.add(AuditLog(actor_type=actor_type, actor_ref=actor_ref, event_type=event_type,
                    entity_type=entity_type, entity_id=str(entity_id), details=details or {}))


def notify(db: Session, user_ref: str, event_type: str, message: str,
           reservation_id: str | None = None) -> None:
    db.add(Notification(user_ref=user_ref, reservation_id=reservation_id,
                        event_type=event_type, message=message))


def alert_once(db: Session, event_type: str, entity_type: str, entity_id: str,
               message: str) -> None:
    exists = db.query(OperationalAlert).filter(
        OperationalAlert.event_type == event_type,
        OperationalAlert.entity_type == entity_type,
        OperationalAlert.entity_id == str(entity_id),
        OperationalAlert.status == "OPEN",
    ).first()
    if not exists:
        db.add(OperationalAlert(event_type=event_type, entity_type=entity_type,
                                entity_id=str(entity_id), message=message, status="OPEN"))


def _serialize_facility(facility: Facility) -> dict:
    return {"id": facility.id, "name": facility.name, "address": facility.address,
            "latitude": facility.latitude, "longitude": facility.longitude,
            "timezone": facility.timezone, "status": facility.status,
            "operating_hours": facility.operating_hours,
            "base_price_per_hour": facility.base_price_per_hour,
            "buffer_policy_minutes": {
                "duration_le_30": facility.buffer_minutes_le_30,
                "duration_31_to_60": facility.buffer_minutes_31_to_60,
                "duration_over_60": facility.buffer_minutes_over_60,
            },
            "created_at": iso_utc(facility.created_at), "updated_at": iso_utc(facility.updated_at)}


from ..slot_specifications import compatible as slot_compatible, details as slot_details

def _serialize_slot(slot: ParkingSlot) -> dict:
    return {**slot_details(slot), "id": slot.id, "slot_code": slot.slot_code, "floor": slot.floor, "zone": slot.zone,
            "vehicle_type": slot.vehicle_type, "operational_status": slot.operational_status,
            "features": slot.features or [], "price_per_hour": slot.price_per_hour,
            "created_at": iso_utc(slot.created_at), "updated_at": iso_utc(slot.updated_at)}


def _serialize_reservation(db: Session, r: Reservation, *, include_qr: bool = False) -> dict:
    session = db.query(ParkingSession).filter(ParkingSession.reservation_id == r.id).first()
    slot = db.get(ParkingSlot, r.slot_id)
    result = {
        "reservation_id": r.id, "reservation_code": r.reservation_code,
        "status": r.status, "user_ref": r.user_ref,
        "vehicle_plate": r.vehicle.plate_number if r.vehicle else None,
        "vehicle_type": r.vehicle.vehicle_type if r.vehicle else None,
        "slot_code": slot.slot_code if slot else None,
        "start_at": iso_utc(r.start_at), "end_at": iso_utc(r.end_at),
        "entry_deadline": iso_utc(r.entry_deadline),
        "hold_expires_at": iso_utc(r.hold_expires_at),
        "scheduled_amount": round(r.scheduled_amount, 2),
        "price_per_hour_snapshot": round(r.price_per_hour_snapshot, 2),
        "buffer_minutes_snapshot": r.buffer_minutes_snapshot,
        "protected_end_at": iso_utc(_reservation_protected_end(r)),
        "amount_paid": round(r.amount_paid, 2),
        "final_amount": None if r.final_amount is None else round(r.final_amount, 2),
        "payment_status": r.payment_status,
        "session": None if not session else {
            "session_id": session.id, "status": session.status,
            "entry_at": iso_utc(session.entry_at), "exit_at": iso_utc(session.exit_at),
            "actual_duration_seconds": session.actual_duration_seconds,
            "calculated_fee": session.calculated_fee,
        },
        "created_at": iso_utc(r.created_at), "updated_at": iso_utc(r.updated_at),
    }
    if include_qr:
        result["qr_token"] = "QR token is issued only in the successful payment response and is not recoverable later"
    return result


def _buffer_minutes(duration_minutes: float, facility: Facility | None = None) -> int:
    """Read the facility policy (or instance defaults before facility creation)."""
    source = facility
    if duration_minutes <= 30:
        return int(source.buffer_minutes_le_30 if source else settings.buffer_minutes_le_30)
    if duration_minutes <= 60:
        return int(source.buffer_minutes_31_to_60 if source else settings.buffer_minutes_31_to_60)
    return int(source.buffer_minutes_over_60 if source else settings.buffer_minutes_over_60)


def protected_end(start_at: datetime, end_at: datetime, *,
                  buffer_minutes: int | None = None, facility: Facility | None = None) -> datetime:
    duration_minutes = (end_at - start_at).total_seconds() / 60
    protected_buffer = _buffer_minutes(duration_minutes, facility) if buffer_minutes is None else buffer_minutes
    return end_at + timedelta(minutes=protected_buffer)


def _reservation_protected_end(reservation: Reservation) -> datetime:
    """A booking retains the buffer policy accepted at booking time."""
    snapshot = getattr(reservation, "buffer_minutes_snapshot", None)
    return protected_end(reservation.start_at, reservation.end_at, buffer_minutes=snapshot)


def _facility_timezone(facility: Facility) -> ZoneInfo:
    try:
        return ZoneInfo(facility.timezone)
    except ZoneInfoNotFoundError as exc:
        raise ParkingError(500, f"Unknown facility timezone: {facility.timezone}") from exc


def _within_operating_hours(facility: Facility, start_at: datetime, end_at: datetime) -> bool:
    tz = _facility_timezone(facility)
    start_local = start_at.replace(tzinfo=timezone.utc).astimezone(tz)
    end_local = end_at.replace(tzinfo=timezone.utc).astimezone(tz)
    hours = facility.operating_hours or {}
    current_date = start_local.date()
    # Half-open reservation end: if it ends exactly at midnight, that next
    # calendar day is not part of the occupied interval.
    last_date = (end_local - timedelta(microseconds=1)).date()
    while current_date <= last_date:
        day_cfg = hours.get(str(current_date.weekday()))
        if not day_cfg:
            return False
        open_h, open_m = (int(x) for x in day_cfg["open"].split(":"))
        close_text = day_cfg["close"]
        close_h, close_m = (int(x) for x in close_text.split(":"))
        day_start = datetime.combine(current_date, datetime_time.min, tzinfo=tz)
        segment_start = max(start_local, day_start)
        segment_end = min(end_local, day_start + timedelta(days=1))
        opens = day_start + timedelta(hours=open_h, minutes=open_m)
        # 24:00 is accepted only as a close value and means the next midnight.
        closes = day_start + timedelta(hours=close_h, minutes=close_m)
        if closes <= opens:
            # Schedules that span midnight must be split across calendar days.
            return False
        if segment_start < opens or segment_end > closes:
            return False
        current_date += timedelta(days=1)
    return True


def _chargeable_hours(start_at: datetime, end_at: datetime) -> int:
    seconds = max(0, (end_at - start_at).total_seconds())
    return max(1, math.ceil(seconds / 3600)) if seconds > 0 else 0


def _hourly_price(db: Session, slot: ParkingSlot) -> float:
    facility = db.get(Facility, settings.facility_id)
    return float(slot.price_per_hour if slot.price_per_hour is not None else facility.base_price_per_hour)


def _lock_write_transaction(db: Session) -> None:
    """Serialize write decisions; SQLite has no row-level FOR UPDATE."""
    if db.get_bind().dialect.name == "sqlite":
        try:
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        except OperationalError as exc:
            raise ParkingError(503, "Database is busy; retry the request") from exc


def _lock_for_slot_transaction(db: Session, slot: ParkingSlot | None = None,
                                vehicle: Vehicle | None = None) -> None:
    """Serialize slot conflict checks; also lock a vehicle against cross-slot double booking."""
    _lock_write_transaction(db)
    if db.get_bind().dialect.name != "sqlite":
        if slot is not None:
            db.execute(select(ParkingSlot).where(ParkingSlot.id == slot.id).with_for_update()).scalar_one_or_none()
        if vehicle is not None:
            # Two concurrent holds for the same vehicle but different slots must serialize too.
            db.execute(select(Vehicle).where(Vehicle.id == vehicle.id).with_for_update()).scalar_one_or_none()


def _slot_conflict_state(db: Session, slot: ParkingSlot, start_at: datetime, end_at: datetime,
                    *, exclude_reservation_id: str | None = None, now: datetime | None = None,
                    candidate_buffer_minutes: int | None = None) -> str | None:
    now = now or utc_now()
    facility = db.get(Facility, settings.facility_id)
    candidate_end_protected = protected_end(
        start_at, end_at, buffer_minutes=candidate_buffer_minutes, facility=facility
    )
    reservations = db.query(Reservation).filter(
        Reservation.slot_id == slot.id,
        Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
        Reservation.start_at < candidate_end_protected,
    ).all()
    blocking = set()
    for existing in reservations:
        if existing.id == exclude_reservation_id:
            continue
        existing_end_protected = _reservation_protected_end(existing)
        if start_at < existing_end_protected and candidate_end_protected > existing.start_at:
            # A stale HELD record blocks only while its payment deadline is live.
            if existing.status == "HELD" and (existing.hold_expires_at is None or existing.hold_expires_at <= now):
                continue
            blocking.add("HELD" if existing.status == "HELD" else "BOOKED")
    # If a live session has already crossed its protected end, it has no reliable
    # planned release time. Do not allocate any new interval on that slot.
    live_sessions = db.query(ParkingSession).join(Reservation).filter(
        Reservation.slot_id == slot.id,
        ParkingSession.status.in_(ACTIVE_SESSION_STATUSES),
        Reservation.id != (exclude_reservation_id or ""),
    ).all()
    for session in live_sessions:
        reservation = session.reservation
        if reservation and (now >= _reservation_protected_end(reservation) or
                            (start_at < _reservation_protected_end(reservation) and candidate_end_protected > reservation.start_at)):
            return "OCCUPIED"
    return "BOOKED" if "BOOKED" in blocking else "HELD" if blocking else None



def _slot_conflicts(db: Session, slot: ParkingSlot, start_at: datetime, end_at: datetime,
                    *, exclude_reservation_id: str | None = None, now: datetime | None = None,
                    candidate_buffer_minutes: int | None = None) -> bool:
    return _slot_conflict_state(db, slot, start_at, end_at,
        exclude_reservation_id=exclude_reservation_id, now=now,
        candidate_buffer_minutes=candidate_buffer_minutes) is not None


def facility_layout(db: Session, start_at: datetime, end_at: datetime,
                    vehicle_type: str, required_features: list[str]) -> dict:
    """Schematic geometry only; authoritative interval states, no customer data."""
    available = {row['slot_code']: row for row in list_available_slots(db, start_at, end_at, vehicle_type, required_features)}
    start, end = as_utc_naive(start_at), as_utc_naive(end_at)
    facility = db.get(Facility, settings.facility_id)
    rows = []
    for slot in db.query(ParkingSlot).order_by(ParkingSlot.floor, ParkingSlot.zone, ParkingSlot.slot_code):
        compatible = slot_compatible(slot, vehicle_type.upper(), required_features)
        state = 'UNAVAILABLE'
        if facility.status == 'OPEN' and slot.operational_status == 'ACTIVE' and compatible and _within_operating_hours(facility, start, end):
            state = _slot_conflict_state(db, slot, start, end) or 'FREE'
            # A concurrent change between queries must never advertise a false free slot.
            if state == 'FREE' and slot.slot_code not in available:
                state = 'UNAVAILABLE'
        rows.append({**slot_details(slot),'slot_code':slot.slot_code,'floor':slot.floor,'zone':slot.zone,
                     'vehicle_type':slot.vehicle_type,'features':slot.features or [],'state':state,
                     'estimated_amount':available[slot.slot_code]['estimated_amount'] if state == 'FREE' else None})
    from ..structure import directory
    areas=directory(db)
    return {'facility_id':facility.id,'geometry':'schematic','currency':'INR','slots':rows,'floors':areas['floors'],'zones':areas['zones'],
            'checked_interval':{'start_at':iso_utc(start),'end_at':iso_utc(end)},'checked_at':iso_utc(utc_now())}


def _validate_new_interval(db: Session, facility: Facility, slot: ParkingSlot,
                           vehicle: Vehicle, start_at: datetime, end_at: datetime,
                           *, exclude_reservation_id: str | None = None) -> None:
    now = utc_now()
    if facility.status != "OPEN":
        raise ParkingError(409, f"Facility is {facility.status.lower()}; new reservations are unavailable")
    if slot.operational_status != "ACTIVE":
        raise ParkingError(409, f"Slot {slot.slot_code} is {slot.operational_status.lower()}")
    if not slot_compatible(slot, vehicle.vehicle_type):
        raise ParkingError(409, f"Slot {slot.slot_code} does not support vehicle type {vehicle.vehicle_type}")
    if start_at <= now - timedelta(seconds=30) or end_at <= now:
        raise ParkingError(422, "Reservation interval must end in the future and start no earlier than 30 seconds ago")
    if (end_at - start_at) > timedelta(hours=24):
        raise ParkingError(422, "Reservation duration cannot exceed 24 hours")
    if not _within_operating_hours(facility, start_at, end_at):
        raise ParkingError(409, "Requested interval is outside facility operating hours")
    if _slot_conflicts(db, slot, start_at, end_at, exclude_reservation_id=exclude_reservation_id, now=now):
        raise ParkingError(409, f"Slot {slot.slot_code} is unavailable for that time interval, including the protected buffer")
    candidate_buffer = _buffer_minutes((end_at - start_at).total_seconds() / 60, facility)
    candidate_end_protected = protected_end(start_at, end_at, buffer_minutes=candidate_buffer)
    vehicle_reservations = db.query(Reservation).filter(
        Reservation.vehicle_id == vehicle.id,
        Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
        Reservation.start_at < candidate_end_protected,
    ).all()
    for existing in vehicle_reservations:
        if existing.id == exclude_reservation_id:
            continue
        if existing.status == "HELD" and (existing.hold_expires_at is None or existing.hold_expires_at <= now):
            continue
        if start_at < _reservation_protected_end(existing) and candidate_end_protected > existing.start_at:
            raise ParkingError(409, "This vehicle already has a conflicting reservation during the requested interval")


def list_available_slots(db: Session, start_at: datetime, end_at: datetime,
                         vehicle_type: str, required_features: list[str] | None = None) -> list[dict]:
    start = as_utc_naive(start_at)
    end = as_utc_naive(end_at)
    if end <= start:
        raise ParkingError(422, "end_at must be after start_at")
    if (end - start) > timedelta(hours=24):
        raise ParkingError(422, "Reservation duration cannot exceed 24 hours")
    now = utc_now()
    if start <= now - timedelta(seconds=30) or end <= now:
        raise ParkingError(422, "Availability interval must end in the future and start no earlier than 30 seconds ago")
    normalized_vehicle_type = vehicle_type.strip().upper()
    if normalized_vehicle_type not in {"CAR", "MOTORCYCLE", "SUV", "VAN", "TRUCK"}:
        raise ParkingError(422, "Unsupported vehicle_type")
    facility = seed_facility(db)
    process_time_events(db)
    if facility.status != "OPEN":
        return []
    features = set(required_features or [])
    slots = db.query(ParkingSlot).filter(
        ParkingSlot.operational_status == "ACTIVE",
    ).order_by(ParkingSlot.floor, ParkingSlot.zone, ParkingSlot.slot_code).all()
    output = []
    for slot in slots:
        if not slot_compatible(slot, normalized_vehicle_type, features):
            continue
        if not _within_operating_hours(facility, start, end):
            continue
        if not _slot_conflicts(db, slot, start, end):
            output.append({**_serialize_slot(slot), "estimated_amount": paisa(_hourly_price(db, slot)) * _chargeable_hours(start, end) / 100})
    return output


def register_vehicle(db: Session, user_ref: str, plate_number: str, vehicle_type: str) -> dict:
    _lock_write_transaction(db)
    plate = normalize_plate(plate_number)
    vehicle_type = vehicle_type.strip().upper()
    if vehicle_type not in {"CAR", "MOTORCYCLE", "SUV", "VAN", "TRUCK"}:
        raise ParkingError(422, "Unsupported vehicle_type")
    existing = db.query(Vehicle).filter(Vehicle.user_ref == user_ref, Vehicle.plate_number == plate).first()
    if existing:
        if existing.vehicle_type != vehicle_type:
            raise ParkingError(409, "This plate is already registered to this user with a different vehicle type")
        db.commit()
        return {"vehicle_id": existing.id, "plate_number": existing.plate_number,
                "vehicle_type": existing.vehicle_type, "active": existing.active}
    # A plate should not be registered to multiple local users in one facility.
    duplicate = db.query(Vehicle).filter(Vehicle.plate_number == plate, Vehicle.active.is_(True)).first()
    if duplicate and duplicate.user_ref != user_ref:
        raise ParkingError(409, "This vehicle plate is already registered to another user")
    vehicle = Vehicle(user_ref=user_ref, plate_number=plate, vehicle_type=vehicle_type, active=True)
    db.add(vehicle)
    audit(db, "CUSTOMER", user_ref, "VEHICLE_REGISTERED", "vehicle", vehicle.id,
          {"plate_number": plate, "vehicle_type": vehicle_type})
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ParkingError(409, "This vehicle plate is already registered in this facility") from exc
    db.refresh(vehicle)
    return {"vehicle_id": vehicle.id, "plate_number": vehicle.plate_number,
            "vehicle_type": vehicle.vehicle_type, "active": vehicle.active}


def create_hold(db: Session, user_ref: str, vehicle_id: str, slot_code: str,
                start_at: datetime, end_at: datetime, *, quoted_paisa: int | None = None, required_features: list[str] | None = None, actor_type: str = "CUSTOMER",
                actor_ref: str | None = None) -> dict:
    start = as_utc_naive(start_at)
    end = as_utc_naive(end_at)
    if end <= start:
        raise ParkingError(422, "end_at must be after start_at")
    facility = seed_facility(db)
    vehicle = db.get(Vehicle, vehicle_id)
    if not vehicle or not vehicle.active or vehicle.user_ref != user_ref:
        raise ParkingError(404, "Registered vehicle not found for this user")
    slot = db.query(ParkingSlot).filter(ParkingSlot.slot_code == slot_code.strip().upper()).first()
    if not slot:
        raise ParkingError(404, "Parking slot not found")
    try:
        _lock_for_slot_transaction(db, slot, vehicle)
        # Re-fetch after acquiring the database write/row lock.
        slot = db.get(ParkingSlot, slot.id, populate_existing=True)
        vehicle = db.get(Vehicle, vehicle.id, populate_existing=True)
        facility = db.get(Facility, facility.id, populate_existing=True)
        if not slot:
            raise ParkingError(404, "Parking slot not found")
        if not vehicle or not vehicle.active or vehicle.user_ref != user_ref:
            raise ParkingError(404, "Registered vehicle not found for this user")
        if not slot_compatible(slot, vehicle.vehicle_type, required_features or []):
            raise ParkingError(409,"Space dimensions, features or charger availability no longer match your request")
        _validate_new_interval(db, facility, slot, vehicle, start, end)
        price = _hourly_price(db, slot)
        duration_minutes = (end - start).total_seconds() / 60
        buffer_snapshot = _buffer_minutes(duration_minutes, facility)
        amount_minor = paisa(price) * _chargeable_hours(start, end)
        if quoted_paisa is not None and amount_minor!=quoted_paisa:
            raise ParkingError(409, "Slot price changed. Review a new quote before confirming.")
        amount = amount_minor/100
        now = utc_now()
        entry_deadline = min(start + timedelta(minutes=settings.entry_window_minutes), end)
        reservation = Reservation(
            reservation_code="PK-" + secrets.token_hex(5).upper(), user_ref=user_ref,
            vehicle_id=vehicle.id, slot_id=slot.id, start_at=start, end_at=end,
            entry_deadline=entry_deadline, status="HELD",
            hold_expires_at=now + timedelta(minutes=settings.hold_minutes),
            scheduled_amount=amount, price_per_hour_snapshot=price,
            buffer_minutes_snapshot=buffer_snapshot,
            amount_paid=0.0, payment_status="PENDING",
        )
        db.add(reservation)
        db.flush()
        audit(db, actor_type, actor_ref or user_ref, "RESERVATION_HOLD_CREATED", "reservation", reservation.id,
              {"slot_code": slot.slot_code, "start_at": iso_utc(start), "end_at": iso_utc(end),
               "hold_expires_at": iso_utc(reservation.hold_expires_at), "amount": amount})
        db.commit()
        return {"reservation_id": reservation.id, "reservation_code": reservation.reservation_code,
                "status": "HELD", "slot_code": slot.slot_code,
                "start_at": iso_utc(start), "end_at": iso_utc(end),
                "hold_expires_at": iso_utc(reservation.hold_expires_at),
                "hold_duration_minutes": settings.hold_minutes,
                "scheduled_amount": amount, "currency": "INR",
                "buffer_minutes_snapshot": buffer_snapshot,
                "protected_end_at": iso_utc(protected_end(start, end, buffer_minutes=buffer_snapshot)),
                "payment_required": True,
                "note": "Payment must succeed before the reservation is confirmed and the QR credential is issued."}
    except ParkingError:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise ParkingError(409, "Reservation conflicts with a concurrent request; refresh availability and retry") from exc
    except OperationalError as exc:
        db.rollback()
        raise ParkingError(503, "Database contention; retry the reservation request") from exc


def _finalize_booking_payment(db: Session, reservation: Reservation, payment: Payment, *,
                              actor_type: str, actor_ref: str, payment_reference: str,
                              provider=None, provider_payment_id: str | None = None) -> dict:
    """Confirm a reservation only after provider truth has been verified."""
    if reservation.status != "HELD" or not reservation.hold_expires_at or reservation.hold_expires_at <= utc_now():
        # A paid-but-expired hold is never converted into a confirmed booking.
        # Attempt a provider refund only when the real provider returned a payment id.
        if provider is not None and provider_payment_id and hasattr(provider, "refund"):
            try:
                refund = provider.refund(payment_id=provider_payment_id,
                    amount_minor=paisa(payment.amount), idempotency_key=f"expired-hold-refund:{payment.id}")
                if str(refund.get("status", "")).lower() == "processed":
                    payment.status = "FAILED"
                    payment.failure_reason = "Paid after hold expiry; provider refund processed"
                    reservation.payment_status = "REFUNDED"
                    reservation.status = "EXPIRED"
                    audit(db, actor_type, actor_ref, "PAYMENT_REFUNDED_AFTER_HOLD_EXPIRY", "reservation", reservation.id,
                          {"payment_id": payment.id, "refund_id": refund.get("id")})
                    db.commit()
                    return {"reservation": _serialize_reservation(db, reservation), "payment_status": "REFUNDED",
                            "message": "Payment arrived after the hold expired. The provider confirmed a refund; no reservation was confirmed."}
            except Exception as exc:
                payment.failure_reason = f"Refund reconciliation required ({type(exc).__name__})"
        else:
            payment.failure_reason = "Payment received after hold expiry; provider reconciliation required"
        payment.status = "PENDING"
        reservation.status = "EXPIRED"
        reservation.payment_status = "RECONCILIATION_REQUIRED"
        audit(db, actor_type, actor_ref, "PAYMENT_AFTER_HOLD_EXPIRY_RECONCILIATION_REQUIRED", "reservation", reservation.id,
              {"payment_id": payment.id})
        db.commit()
        return {"reservation": _serialize_reservation(db, reservation), "payment_status": "RECONCILIATION_REQUIRED",
                "message": "Payment was detected after the hold expired. No booking was confirmed; support reconciliation is required."}

    raw_qr = secrets.token_urlsafe(36)
    reservation.qr_token_hash = token_hash(raw_qr)
    reservation.status = "CONFIRMED"
    reservation.hold_expires_at = None
    reservation.amount_paid = (paisa(reservation.amount_paid) + paisa(payment.amount)) / 100
    reservation.payment_status = "SUCCEEDED"
    reservation.updated_at = utc_now()
    payment.status = "SUCCEEDED"
    payment.provider_reference = payment_reference
    payment.failure_reason = None
    payment.updated_at = utc_now()
    notify(db, reservation.user_ref, "BOOKING_CONFIRMED",
           f"Booking {reservation.reservation_code} is confirmed for slot {reservation.slot.slot_code}.", reservation.id)
    audit(db, actor_type, actor_ref, "BOOKING_CONFIRMED", "reservation", reservation.id,
          {"payment_id": payment.id, "slot_code": reservation.slot.slot_code, "amount": payment.amount,
           "provider": "razorpay" if provider is not None else "mock"})
    db.commit()
    db.refresh(reservation)
    return {"reservation": _serialize_reservation(db, reservation), "payment_status": "SUCCEEDED",
            "payment_reference": payment_reference, "qr_token": raw_qr,
            "qr_usage": "Stateful single reservation credential: accepted for entry once and then for the matching active session's exit."}


def complete_booking_payment(db: Session, reservation_id: str, user_ref: str,
                             provider=None, *, actor_type: str = "CUSTOMER",
                             actor_ref: str | None = None) -> dict:
    provider = provider or adapters.payment_provider
    audit_ref = actor_ref or user_ref
    _lock_write_transaction(db)
    reservation_query = db.query(Reservation).options(joinedload(Reservation.vehicle)).filter(
        Reservation.id == reservation_id)
    if db.get_bind().dialect.name != "sqlite":
        reservation_query = reservation_query.with_for_update()
    reservation = reservation_query.first()
    if not reservation or (actor_type == "CUSTOMER" and reservation.user_ref != user_ref):
        raise ParkingError(404, "Reservation not found")
    if reservation.status == "CONFIRMED" and reservation.qr_token_hash:
        return {"reservation": _serialize_reservation(db, reservation), "payment_status": "SUCCEEDED",
                "qr_token": None, "qr_token_note": "QR credential is only returned once, on initial successful payment."}
    if reservation.status != "HELD":
        raise ParkingError(409, f"Reservation is {reservation.status.lower()} and cannot be paid")
    now = utc_now()
    if not reservation.hold_expires_at or reservation.hold_expires_at <= now:
        reservation.status = "EXPIRED"
        reservation.payment_status = "EXPIRED"
        audit(db, actor_type, audit_ref, "HOLD_EXPIRED_BEFORE_PAYMENT", "reservation", reservation.id)
        db.commit()
        raise ParkingError(409, "The 5-minute hold has expired; create a new hold")

    if hasattr(provider, "create_payment_link"):
        # A pending link is reused on repeat requests. A transport timeout during
        # link creation is deliberately not retried blindly because the provider
        # may have accepted the request even if its response was lost.
        pending = db.query(Payment).filter(Payment.reservation_id == reservation.id,
            Payment.purpose == "BOOKING", Payment.status == "PENDING").order_by(Payment.created_at.desc()).first()
        if pending:
            link = db.query(PaymentLink).filter(PaymentLink.payment_id == pending.id).first()
            if link:
                db.commit()
                return {"reservation": _serialize_reservation(db, reservation), "payment_status": "PENDING",
                        "payment_reference": link.provider_link_id, "checkout_url": link.checkout_url,
                        "amount": round(pending.amount, 2), "currency": "INR", "idempotent_replay": True}
            if pending.failure_reason in {"LINK_CREATION_IN_PROGRESS", "LINK_CREATION_UNCERTAIN"}:
                raise ParkingError(503, "Payment-link creation has an uncertain provider outcome. Do not retry automatically; reconcile the reference with the payment provider.")
            payment = pending
        else:
            attempt = db.query(Payment).filter(Payment.reservation_id == reservation.id,
                Payment.purpose == "BOOKING").count() + 1
            payment = Payment(reservation_id=reservation.id,
                idempotency_key=f"booking:{reservation.id}:{attempt}", purpose="BOOKING",
                amount=reservation.scheduled_amount, status="PENDING", failure_reason="LINK_CREATION_IN_PROGRESS")
            db.add(payment)
            db.flush()
            db.commit()  # Persist intent before external side effect.
            db.refresh(payment)
        reference_id = ("pf-" + payment.id.replace("-", ""))[:40]
        try:
            remote = provider.create_payment_link(amount_minor=paisa(payment.amount),
                reference_id=reference_id, description=f"ParkFlow booking {reservation.reservation_code}",
                expire_by=int(reservation.hold_expires_at.replace(tzinfo=timezone.utc).timestamp()))
            link = PaymentLink(payment_id=payment.id, provider_link_id=remote["id"],
                reference_id=reference_id, checkout_url=remote["short_url"],
                provider_status=str(remote.get("status", "created")))
            db.add(link)
            payment.provider_reference = remote["id"]
            payment.failure_reason = None
            reservation.payment_status = "PENDING"
            payment.updated_at = utc_now()
            db.commit()
            return {"reservation": _serialize_reservation(db, reservation), "payment_status": "PENDING",
                    "payment_reference": remote["id"], "checkout_url": remote["short_url"],
                    "amount": round(payment.amount, 2), "currency": "INR",
                    "message": "Complete payment using the secure provider checkout. ParkFlow will confirm only after server-side verification."}
        except Exception as exc:
            db.rollback()
            payment = db.get(Payment, payment.id)
            if payment:
                payment.failure_reason = "LINK_CREATION_UNCERTAIN"
                payment.updated_at = utc_now()
                db.commit()
            raise ParkingError(503, "Could not verify whether the payment provider created the link. Automatic retry is blocked to prevent duplicate collection.") from exc

    attempt = db.query(Payment).filter(Payment.reservation_id == reservation.id,
        Payment.purpose == "BOOKING").count() + 1
    idempotency_key = f"booking:{reservation.id}:{attempt}"
    payment = Payment(reservation_id=reservation.id, idempotency_key=idempotency_key,
                      purpose="BOOKING", amount=reservation.scheduled_amount, status="PENDING")
    db.add(payment)
    db.flush()
    result = provider.charge(amount=payment.amount, idempotency_key=idempotency_key, purpose="BOOKING")
    payment.provider_reference = result.provider_reference
    payment.updated_at = utc_now()
    if not result.succeeded:
        payment.status = "FAILED"
        payment.failure_reason = result.failure_reason
        reservation.payment_status = "FAILED"
        audit(db, actor_type, audit_ref, "BOOKING_PAYMENT_FAILED", "reservation", reservation.id,
              {"payment_id": payment.id, "reason": result.failure_reason})
        db.commit()
        return {"reservation": _serialize_reservation(db, reservation), "payment_status": "FAILED",
                "qr_token": None, "message": "Sandbox payment declined. The hold remains active until its 5-minute expiry; retry payment or create a new hold."}
    return _finalize_booking_payment(db, reservation, payment, actor_type=actor_type,
        actor_ref=audit_ref, payment_reference=result.provider_reference)


def reconcile_booking_payment(db: Session, reservation_id: str, user_ref: str,
                              provider=None, *, actor_type: str = "CUSTOMER",
                              actor_ref: str | None = None) -> dict:
    """Fetch provider truth and finalize only a fully paid, exact-amount INR link."""
    provider = provider or adapters.payment_provider
    audit_ref = actor_ref or user_ref
    if not hasattr(provider, "fetch_payment_link"):
        raise ParkingError(409, "This booking uses sandbox payment; no provider reconciliation is available")
    reservation = db.query(Reservation).options(joinedload(Reservation.vehicle)).filter(
        Reservation.id == reservation_id).first()
    if not reservation or (actor_type == "CUSTOMER" and reservation.user_ref != user_ref):
        raise ParkingError(404, "Reservation not found")
    if reservation.status == "CONFIRMED" and reservation.qr_token_hash:
        return {"reservation": _serialize_reservation(db, reservation), "payment_status": "SUCCEEDED",
                "qr_token": None, "message": "Payment is confirmed. The QR credential was issued in the original confirmation response."}
    payment_link = db.query(PaymentLink).join(Payment, Payment.id == PaymentLink.payment_id).filter(
        Payment.reservation_id == reservation.id, Payment.purpose == "BOOKING").order_by(Payment.created_at.desc()).first()
    if not payment_link:
        raise ParkingError(404, "No real payment attempt exists for this reservation")
    payment = db.get(Payment, payment_link.payment_id)
    try:
        remote = provider.fetch_payment_link(payment_link.provider_link_id)
    except Exception as exc:
        raise ParkingError(503, "Payment provider status is temporarily unavailable; no booking status was changed") from exc
    remote_reference = str(remote.get("reference_id", ""))
    remote_amount = int(remote.get("amount", -1))
    amount_paid = int(remote.get("amount_paid", 0))
    currency = str(remote.get("currency", "")).upper()
    status = str(remote.get("status", "")).lower()
    expected_amount = paisa(payment.amount)
    if remote_reference != payment_link.reference_id or remote_amount != expected_amount or currency != "INR":
        payment_link.provider_status = "mismatch"
        payment.failure_reason = "Provider payment-link identity, amount or currency mismatch"
        payment.updated_at = utc_now()
        audit(db, actor_type, audit_ref, "PAYMENT_PROVIDER_MISMATCH", "reservation", reservation.id,
              {"payment_id": payment.id, "provider_link_id": payment_link.provider_link_id})
        db.commit()
        raise ParkingError(409, "Provider payment details do not match this booking. It was not confirmed; contact support.")
    payment_link.provider_status = status[:32]
    payments = remote.get("payments") if isinstance(remote.get("payments"), list) else []
    provider_payment_id = remote.get("payment_id")
    if not provider_payment_id and payments:
        first = payments[0] if isinstance(payments[0], dict) else {}
        provider_payment_id = first.get("payment_id") or first.get("id")
    if status != "paid" or amount_paid != expected_amount:
        if status in {"expired", "cancelled"} and amount_paid == 0:
            payment.status = "FAILED"
            payment.failure_reason = f"Payment link {status}"
            reservation.payment_status = "FAILED"
            payment.updated_at = utc_now()
        db.commit()
        return {"reservation": _serialize_reservation(db, reservation), "payment_status": "PENDING",
                "checkout_url": payment_link.checkout_url, "provider_status": status,
                "message": "Payment is not yet fully verified. The reservation remains unconfirmed."}
    if amount_paid != expected_amount:
        raise ParkingError(409, "Provider reports an unexpected paid amount. The reservation was not confirmed.")
    payment_link.provider_payment_id = str(provider_payment_id) if provider_payment_id else None
    payment.provider_reference = payment_link.provider_link_id
    return _finalize_booking_payment(db, reservation, payment, actor_type=actor_type,
        actor_ref=audit_ref, payment_reference=payment_link.provider_link_id,
        provider=provider, provider_payment_id=str(provider_payment_id) if provider_payment_id else None)


def refresh_reservation_qr_credential(db: Session, reservation_id: str, user_ref: str,
                                      *, actor_type: str = "CUSTOMER", actor_ref: str | None = None) -> dict:
    """Rotate a confirmed reservation's QR secret before entry if the first delivery was lost."""
    audit_ref = actor_ref or user_ref
    _lock_write_transaction(db)
    query = db.query(Reservation).filter(Reservation.id == reservation_id)
    if db.get_bind().dialect.name != "sqlite":
        query = query.with_for_update()
    reservation = query.first()
    if not reservation or (actor_type == "CUSTOMER" and reservation.user_ref != user_ref):
        raise ParkingError(404, "Reservation not found")
    if reservation.status != "CONFIRMED" or reservation.payment_status != "SUCCEEDED" or not reservation.qr_token_hash:
        raise ParkingError(409, "A QR credential is available only for a payment-confirmed reservation")
    session = db.query(ParkingSession).filter(ParkingSession.reservation_id == reservation.id).first()
    if session:
        raise ParkingError(409, "The reservation has entered its access lifecycle; an existing QR credential cannot be rotated")
    raw_qr = secrets.token_urlsafe(36)
    reservation.qr_token_hash = token_hash(raw_qr)
    reservation.updated_at = utc_now()
    audit(db, actor_type, audit_ref, "QR_CREDENTIAL_ROTATED_BEFORE_ENTRY", "reservation", reservation.id)
    db.commit()
    return {"reservation": _serialize_reservation(db, reservation), "qr_token": raw_qr,
            "qr_usage": "Previous credential revoked; this replacement remains single-entry and reservation-bound."}


def _deny(db: Session, status_code: int, detail: str, *, actor_type: str, actor_ref: str,
          event: str, entity_type: str = "access", entity_id: str = "unknown", details: dict | None = None):
    audit(db, actor_type, actor_ref, event, entity_type, entity_id, {"reason": detail, **(details or {})})
    db.commit()
    raise ParkingError(status_code, detail)


def _assert_access_window(reservation: Reservation, now: datetime) -> None:
    early_start = reservation.start_at - timedelta(minutes=settings.early_entry_minutes)
    if now < early_start:
        raise ParkingError(409, "Entry is too early for this booking")
    if now > reservation.entry_deadline:
        raise ParkingError(409, "Entry deadline has passed; booking can no longer be used for entry")


def _new_gate_command(db: Session, session: ParkingSession, direction: str, gate_id: str) -> GateCommand:
    previous_attempts = db.query(GateCommand).filter(
        GateCommand.session_id == session.id, GateCommand.direction == direction).count()
    command = GateCommand(
        idempotency_key=f"{direction.lower()}:{session.id}:{previous_attempts + 1}",
        gate_id=gate_id, direction=direction, session_id=session.id, status="QUEUED", attempts=0)
    db.add(command)
    db.flush()
    return command


def _dispatch_gate_command(db: Session, command_id: str, *, actor_type: str, actor_ref: str) -> dict:
    command = db.get(GateCommand, command_id)
    if not command:
        raise ParkingError(404, "Gate command not found")
    if command.status == "ACKNOWLEDGED":
        return {"gate_status": "OPENED", "command_id": command.id, "idempotent_replay": True}
    session = db.query(ParkingSession).filter(ParkingSession.id == command.session_id).first()
    if not session:
        raise ParkingError(404, "Parking session not found")
    command.attempts += 1
    db.commit()  # persist command before the external side effect (outbox-style)
    result = adapters.barrier_controller.open_barrier(gate_id=command.gate_id,
                                                       command_id=command.idempotency_key,
                                                       direction=command.direction)
    command = db.get(GateCommand, command_id)
    session = db.query(ParkingSession).filter(ParkingSession.id == command.session_id).first()
    reservation = db.query(Reservation).filter(Reservation.id == session.reservation_id).first()
    now = utc_now()
    if result.acknowledged:
        command.status = "ACKNOWLEDGED"
        command.last_error = None
        if command.direction == "ENTRY":
            if session.status == "ENTRY_PENDING":
                session.status = "ACTIVE"
                session.entry_at = now
                session.entry_gate_id = command.gate_id
                session.updated_at = now
                notify(db, reservation.user_ref, "ENTRY_CONFIRMED",
                       f"Entry recorded for reservation {reservation.reservation_code}.", reservation.id)
                audit(db, actor_type, actor_ref, "ENTRY_BARRIER_OPENED", "session", session.id,
                      {"gate_id": command.gate_id, "command_id": command.id})
        else:
            if session.status == "EXIT_PENDING":
                session.status = "CLOSED"
                # Bill duration uses the time at which exit was authorized, not the
                # later hardware acknowledgement latency. That is the timestamp
                # used by calculated_fee above.
                session.exit_at = session.exit_at or now
                session.actual_duration_seconds = max(0, int((session.exit_at - session.entry_at).total_seconds())) if session.entry_at else 0
                session.updated_at = now
                session.final_payment_status = "SUCCEEDED"
                reservation.status = "COMPLETED"
                reservation.final_amount = session.calculated_fee
                reservation.payment_status = "SUCCEEDED"
                reservation.updated_at = now
                notify(db, reservation.user_ref, "SESSION_COMPLETED",
                       f"Parking session completed. Actual duration: {session.actual_duration_seconds} seconds. Final fee: ₹{session.calculated_fee:.2f}.", reservation.id)
                for overstay_alert in db.query(OperationalAlert).filter(
                    OperationalAlert.entity_type == "session", OperationalAlert.entity_id == session.id,
                    OperationalAlert.event_type == "SESSION_OVERSTAY", OperationalAlert.status == "OPEN").all():
                    overstay_alert.status = "RESOLVED"
                    overstay_alert.resolved_at = now
                audit(db, actor_type, actor_ref, "EXIT_BARRIER_OPENED_SESSION_CLOSED", "session", session.id,
                      {"gate_id": command.gate_id, "command_id": command.id,
                       "actual_duration_seconds": session.actual_duration_seconds,
                       "calculated_fee": session.calculated_fee})
        db.commit()
        return {"gate_status": "OPENED", "command_id": command.id,
                "controller_reference": result.controller_reference,
                "session_status": session.status}

    command.status = "FAILED"
    command.last_error = result.failure_reason or "Barrier controller did not acknowledge"
    if command.direction == "EXIT" and session.status == "EXIT_PENDING":
        session.status = "OVERSTAY" if reservation and utc_now() >= _reservation_protected_end(reservation) else "ACTIVE"
        session.exit_at = None
        session.updated_at = now
    alert_once(db, "BARRIER_COMMAND_FAILED", "gate_command", command.id,
               f"Barrier command failed for {command.direction} at gate {command.gate_id}: {command.last_error}")
    audit(db, actor_type, actor_ref, "BARRIER_COMMAND_FAILED", "gate_command", command.id,
          {"gate_id": command.gate_id, "direction": command.direction, "reason": command.last_error})
    db.commit()
    raise ParkingError(503, f"Barrier controller failed to acknowledge the command. Staff fallback/retry is required. Command ID: {command.id}")


def _entry_for_reservation(db: Session, reservation: Reservation, plate: str, gate_id: str,
                           actor_type: str, actor_ref: str) -> dict:
    plate = normalize_plate(plate)
    vehicle = db.get(Vehicle, reservation.vehicle_id)
    now = utc_now()
    if not vehicle or vehicle.plate_number != plate:
        _deny(db, 403, "Observed plate does not match the registered vehicle", actor_type=actor_type,
              actor_ref=actor_ref, event="ENTRY_REJECTED_PLATE_MISMATCH", entity_type="reservation",
              entity_id=reservation.id, details={"observed_plate": plate})
    facility = seed_facility(db)
    if facility.status != "OPEN":
        _deny(db, 409, f"Facility is {facility.status.lower()}; entry is not authorized", actor_type=actor_type,
              actor_ref=actor_ref, event="ENTRY_REJECTED_FACILITY_CLOSED", entity_type="reservation", entity_id=reservation.id)
    try:
        _assert_access_window(reservation, now)
    except ParkingError as exc:
        _deny(db, exc.status_code, exc.detail, actor_type=actor_type, actor_ref=actor_ref,
              event="ENTRY_REJECTED_TIME_WINDOW", entity_type="reservation", entity_id=reservation.id)
    if reservation.status != "CONFIRMED":
        _deny(db, 409, f"Reservation status {reservation.status} does not allow entry", actor_type=actor_type,
              actor_ref=actor_ref, event="ENTRY_REJECTED_RESERVATION_STATE", entity_type="reservation", entity_id=reservation.id)
    session = db.query(ParkingSession).filter(ParkingSession.reservation_id == reservation.id).first()
    if session:
        if session.status in {"ACTIVE", "OVERSTAY"}:
            return {"status": "ALREADY_ENTERED", "session_id": session.id,
                    "session_status": session.status, "barrier_opened": False, "idempotent": True}
        if session.status == "ENTRY_PENDING":
            command = db.query(GateCommand).filter(GateCommand.session_id == session.id,
                GateCommand.direction == "ENTRY").order_by(GateCommand.created_at.desc()).first()
            if command and command.status in {"QUEUED", "FAILED"}:
                # A timed-out/failed command can have an ambiguous physical outcome.
                # Never let a retry arriving at another gate open the previous gate remotely.
                if command.gate_id != gate_id:
                    _deny(db, 409,
                          f"Entry is still pending at gate {command.gate_id}; retry there or use audited staff assistance.",
                          actor_type=actor_type, actor_ref=actor_ref, event="ENTRY_RETRY_WRONG_GATE",
                          entity_type="session", entity_id=session.id,
                          details={"pending_gate_id": command.gate_id, "requested_gate_id": gate_id})
                if command.status == "FAILED":
                    # Retry at the same physical gate with a fresh command ID; the controller
                    # must still deduplicate each command ID persistently.
                    command = _new_gate_command(db, session, "ENTRY", gate_id)
                    db.commit()
                return _dispatch_gate_command(db, command.id, actor_type=actor_type, actor_ref=actor_ref)
        _deny(db, 409, "This QR credential has already been consumed or the session is closed", actor_type=actor_type,
              actor_ref=actor_ref, event="ENTRY_REPLAY_REJECTED", entity_type="reservation", entity_id=reservation.id)
    occupying_session = db.query(ParkingSession).join(Reservation).filter(
        Reservation.slot_id == reservation.slot_id,
        Reservation.id != reservation.id,
        ParkingSession.status.in_(ACTIVE_SESSION_STATUSES),
    ).first()
    if occupying_session:
        _deny(db, 409,
              f"Assigned slot {reservation.slot.slot_code} has not been cleared by its previous session; barrier remains closed.",
              actor_type=actor_type, actor_ref=actor_ref, event="ENTRY_REJECTED_SLOT_STILL_OCCUPIED",
              entity_type="reservation", entity_id=reservation.id,
              details={"occupying_session_id": occupying_session.id})
    session = ParkingSession(reservation_id=reservation.id, status="ENTRY_PENDING")
    db.add(session)
    db.flush()
    command = _new_gate_command(db, session, "ENTRY", gate_id)
    audit(db, actor_type, actor_ref, "ENTRY_VALIDATED", "reservation", reservation.id,
          {"slot_code": reservation.slot.slot_code, "gate_id": gate_id})
    db.commit()
    result = _dispatch_gate_command(db, command.id, actor_type=actor_type, actor_ref=actor_ref)
    return {"status": "ENTRY_AUTHORIZED", "reservation_id": reservation.id,
            "session_id": session.id, "session_status": result.get("session_status", "ACTIVE"),
            "barrier_opened": True, "gate_command": result}


def access_entry(db: Session, qr_token: str, observed_plate: str, gate_id: str,
                 *, actor_type: str = "DEVICE", actor_ref: str = "gate-device") -> dict:
    _lock_write_transaction(db)
    raw_hash = token_hash(qr_token)
    reservation_query = db.query(Reservation).options(joinedload(Reservation.vehicle), joinedload(Reservation.slot)).filter(
        Reservation.qr_token_hash == raw_hash)
    if db.get_bind().dialect.name != "sqlite":
        reservation_query = reservation_query.with_for_update()
    reservation = reservation_query.first()
    plate = normalize_plate(observed_plate)
    if not reservation:
        _deny(db, 401, "Unknown QR credential", actor_type=actor_type, actor_ref=actor_ref,
              event="ENTRY_REJECTED_UNKNOWN_QR", entity_id=hashlib.sha256(raw_hash.encode()).hexdigest()[:16])
    return _entry_for_reservation(db, reservation, plate, gate_id, actor_type, actor_ref)


def _begin_exit_payment_link(db: Session, reservation: Reservation, session: ParkingSession,
                             amount_due: float, actor_type: str, actor_ref: str) -> dict:
    """Create/reuse a provider checkout for an exit adjustment without opening the gate."""
    provider = adapters.payment_provider
    if not hasattr(provider, "create_payment_link"):
        raise ParkingError(503, "The configured payment provider cannot create a secure exit checkout.")
    existing = db.query(Payment).filter(
        Payment.reservation_id == reservation.id,
        Payment.purpose == "EXIT_ADJUSTMENT",
        Payment.idempotency_key.like(f"exit-adjustment:{session.id}:%"),
        Payment.status == "PENDING",
    ).order_by(Payment.created_at.desc()).first()
    if existing:
        link = db.query(PaymentLink).filter(PaymentLink.payment_id == existing.id).first()
        if link:
            return {"status": "PAYMENT_REQUIRED", "session_id": session.id,
                    "payment_status": "PENDING", "checkout_url": link.checkout_url,
                    "amount_due": amount_due, "currency": "INR", "idempotent_replay": True}
        if existing.failure_reason in {"LINK_CREATION_IN_PROGRESS", "LINK_CREATION_UNCERTAIN"}:
            raise ParkingError(503, "Exit checkout creation is uncertain; automatic retry is blocked to prevent duplicate collection.")
        payment = existing
    else:
        attempt = db.query(Payment).filter(
            Payment.reservation_id == reservation.id,
            Payment.purpose == "EXIT_ADJUSTMENT",
            Payment.idempotency_key.like(f"exit-adjustment:{session.id}:%"),
        ).count() + 1
        payment = Payment(reservation_id=reservation.id,
            idempotency_key=f"exit-adjustment:{session.id}:{attempt}",
            purpose="EXIT_ADJUSTMENT", amount=amount_due, status="PENDING",
            failure_reason="LINK_CREATION_IN_PROGRESS")
        db.add(payment)
        db.flush()
        db.commit()  # Persist intent before the remote side effect.
        db.refresh(payment)
    reference_id = ("pf-exit-" + payment.id.replace("-", ""))[:40]
    try:
        expires = int((datetime.now(timezone.utc) + timedelta(minutes=15)).timestamp())
        remote = provider.create_payment_link(amount_minor=paisa(payment.amount),
            reference_id=reference_id, description=f"ParkFlow exit adjustment {reservation.reservation_code}",
            expire_by=expires)
        link = PaymentLink(payment_id=payment.id, provider_link_id=remote["id"],
            reference_id=reference_id, checkout_url=remote["short_url"],
            provider_status=str(remote.get("status", "created")))
        db.add(link)
        payment.provider_reference = remote["id"]
        payment.failure_reason = None
        payment.updated_at = utc_now()
        db.commit()
        return {"status": "PAYMENT_REQUIRED", "session_id": session.id,
                "payment_status": "PENDING", "checkout_url": remote["short_url"],
                "amount_due": round(payment.amount, 2), "currency": "INR",
                "message": "Complete the secure exit-fee checkout, then rescan the QR. The gate remains closed until server-side verification."}
    except Exception as exc:
        db.rollback()
        pending = db.get(Payment, payment.id)
        if pending:
            pending.failure_reason = "LINK_CREATION_UNCERTAIN"
            pending.updated_at = utc_now()
            db.commit()
        raise ParkingError(503, "Exit checkout creation has an uncertain provider outcome; automatic retry is blocked.") from exc


def _exit_for_session(db: Session, reservation: Reservation, session: ParkingSession, plate: str,
                      gate_id: str, actor_type: str, actor_ref: str) -> dict:
    vehicle = db.get(Vehicle, reservation.vehicle_id)
    plate = normalize_plate(plate)
    if not vehicle or vehicle.plate_number != plate:
        _deny(db, 403, "Observed plate does not match the registered vehicle", actor_type=actor_type,
              actor_ref=actor_ref, event="EXIT_REJECTED_PLATE_MISMATCH", entity_type="reservation",
              entity_id=reservation.id, details={"observed_plate": plate})
    if session.status == "CLOSED" or reservation.status == "COMPLETED":
        _deny(db, 409, "Session is already closed; QR replay is rejected", actor_type=actor_type,
              actor_ref=actor_ref, event="EXIT_REPLAY_REJECTED", entity_type="session", entity_id=session.id)
    if session.status == "EXIT_PENDING":
        command = db.query(GateCommand).filter(GateCommand.session_id == session.id,
            GateCommand.direction == "EXIT").order_by(GateCommand.created_at.desc()).first()
        if command and command.status in {"QUEUED", "FAILED"}:
            # Same physical gate only: a prior command may have opened without a received ACK.
            if command.gate_id != gate_id:
                _deny(db, 409,
                      f"Exit is still pending at gate {command.gate_id}; retry there or use audited staff assistance.",
                      actor_type=actor_type, actor_ref=actor_ref, event="EXIT_RETRY_WRONG_GATE",
                      entity_type="session", entity_id=session.id,
                      details={"pending_gate_id": command.gate_id, "requested_gate_id": gate_id})
            if command.status == "FAILED":
                command = _new_gate_command(db, session, "EXIT", gate_id)
                db.commit()
            return _dispatch_gate_command(db, command.id, actor_type=actor_type, actor_ref=actor_ref)
        _deny(db, 409, "Exit is already being processed", actor_type=actor_type, actor_ref=actor_ref,
              event="EXIT_DUPLICATE_PENDING", entity_type="session", entity_id=session.id)
    if session.status not in {"ACTIVE", "OVERSTAY"}:
        _deny(db, 409, f"Session state {session.status} does not allow exit", actor_type=actor_type,
              actor_ref=actor_ref, event="EXIT_REJECTED_SESSION_STATE", entity_type="session", entity_id=session.id)
    last_exit_command = db.query(GateCommand).filter(
        GateCommand.session_id == session.id, GateCommand.direction == "EXIT"
    ).order_by(GateCommand.created_at.desc()).first()
    if last_exit_command and last_exit_command.status == "FAILED" and last_exit_command.gate_id != gate_id:
        _deny(db, 409,
              f"The last exit attempt was at gate {last_exit_command.gate_id}; retry there or use audited staff assistance.",
              actor_type=actor_type, actor_ref=actor_ref, event="EXIT_RETRY_WRONG_GATE",
              entity_type="session", entity_id=session.id,
              details={"pending_gate_id": last_exit_command.gate_id, "requested_gate_id": gate_id})
    now = utc_now()
    if not session.entry_at:
        _deny(db, 409, "Session has no recorded entry time", actor_type=actor_type, actor_ref=actor_ref,
              event="EXIT_REJECTED_MISSING_ENTRY", entity_type="session", entity_id=session.id)
    duration_seconds = max(0, int((now - session.entry_at).total_seconds()))
    rate_snapshot = (reservation.price_per_hour_snapshot
                     if reservation.price_per_hour_snapshot is not None
                     else _hourly_price(db, reservation.slot))
    final_fee = paisa(rate_snapshot) * _chargeable_hours(session.entry_at, now)/100
    amount_due = max(0,paisa(final_fee)-paisa(reservation.amount_paid))/100
    if amount_due > 0:
        exit_payments = db.query(Payment).filter(
            Payment.reservation_id == reservation.id,
            Payment.purpose == "EXIT_ADJUSTMENT",
            Payment.idempotency_key.like(f"exit-adjustment:{session.id}:%"),
        ).order_by(Payment.created_at.desc(), Payment.id.desc()).all()
        settled = next((row for row in exit_payments
                        if row.status == "SUCCEEDED" and paisa(row.amount) == paisa(amount_due)), None)
        pending = next((row for row in exit_payments if row.status == "PENDING"), None)
        if settled:
            # A retry after provider settlement must not collect the same exit fee again.
            session.final_payment_status = "SUCCEEDED"
        elif pending and hasattr(adapters.payment_provider, "fetch_payment_link"):
            link = db.query(PaymentLink).filter(PaymentLink.payment_id == pending.id).first()
            if not link:
                raise ParkingError(503, "Exit payment creation has an uncertain outcome; staff reconciliation is required before another payment attempt.")
            try:
                remote = adapters.payment_provider.fetch_payment_link(link.provider_link_id)
            except Exception as exc:
                raise ParkingError(503, "Exit payment status is temporarily unavailable; the gate remains closed.") from exc
            expected_ref = link.reference_id
            expected_amount = paisa(pending.amount)
            if (str(remote.get("reference_id", "")) != expected_ref
                    or int(remote.get("amount", -1)) != expected_amount
                    or str(remote.get("currency", "")).upper() != "INR"):
                link.provider_status = "mismatch"
                pending.failure_reason = "Exit payment provider identity, amount or currency mismatch"
                db.commit()
                raise ParkingError(409, "Exit payment details do not match this session. The gate remains closed; contact support.")
            remote_status = str(remote.get("status", "")).lower()
            amount_paid = int(remote.get("amount_paid", 0))
            if remote_status == "paid" and amount_paid == expected_amount:
                pending.status = "SUCCEEDED"
                pending.failure_reason = None
                pending.updated_at = now
                link.provider_status = remote_status
                payments = remote.get("payments") if isinstance(remote.get("payments"), list) else []
                if payments and isinstance(payments[0], dict):
                    link.provider_payment_id = str(payments[0].get("payment_id") or payments[0].get("id") or "") or None
                db.commit()
                reservation.amount_paid = (paisa(reservation.amount_paid) + expected_amount) / 100
                reservation.payment_status = "SUCCEEDED"
                session.final_payment_status = "SUCCEEDED"
            elif remote_status in {"expired", "cancelled"} and amount_paid == 0:
                pending.status = "FAILED"
                pending.failure_reason = f"Payment link {remote_status}"
                pending.updated_at = now
                link.provider_status = remote_status
                db.commit()
                return _begin_exit_payment_link(db, reservation, session, amount_due, actor_type, actor_ref)
            else:
                link.provider_status = remote_status[:32]
                db.commit()
                return {"status": "PAYMENT_REQUIRED", "session_id": session.id,
                        "payment_status": "PENDING", "checkout_url": link.checkout_url,
                        "amount_due": amount_due, "currency": "INR",
                        "message": "Complete the secure exit-fee checkout, then rescan the QR. The gate remains closed until the payment is verified."}
        elif pending:
            # The synchronous mock provider should never leave a pending charge.
            raise ParkingError(503, "Exit payment is pending reconciliation; the gate remains closed.")
        elif hasattr(adapters.payment_provider, "create_payment_link"):
            return _begin_exit_payment_link(db, reservation, session, amount_due, actor_type, actor_ref)
        else:
            attempt = len(exit_payments) + 1
            idempotency = f"exit-adjustment:{session.id}:{attempt}"
            payment = Payment(reservation_id=reservation.id, idempotency_key=idempotency,
                              purpose="EXIT_ADJUSTMENT", amount=amount_due, status="PENDING")
            db.add(payment)
            db.flush()
            result = adapters.payment_provider.charge(amount=amount_due, idempotency_key=idempotency, purpose="EXIT_ADJUSTMENT")
            payment.status = "SUCCEEDED" if result.succeeded else "FAILED"
            payment.provider_reference = result.provider_reference
            payment.failure_reason = result.failure_reason
            payment.updated_at = now
            if not result.succeeded:
                session.final_payment_status = "FAILED"
                audit(db, actor_type, actor_ref, "EXIT_PAYMENT_FAILED", "session", session.id,
                      {"amount_due": amount_due, "reason": result.failure_reason})
                db.commit()
                raise ParkingError(402, "Exit fee adjustment failed. The session remains active; retry payment or use staff assistance.")
            reservation.amount_paid = (paisa(reservation.amount_paid)+paisa(amount_due))/100
            reservation.payment_status = "SUCCEEDED"
            session.final_payment_status = "SUCCEEDED"
    else:
        session.final_payment_status = "SUCCEEDED"
    session.calculated_fee = final_fee
    session.actual_duration_seconds = duration_seconds
    session.exit_at = now
    session.status = "EXIT_PENDING"
    session.updated_at = now
    command = _new_gate_command(db, session, "EXIT", gate_id)
    audit(db, actor_type, actor_ref, "EXIT_VALIDATED", "session", session.id,
          {"gate_id": gate_id, "duration_seconds": duration_seconds, "calculated_fee": final_fee,
           "amount_due": amount_due})
    db.commit()
    result = _dispatch_gate_command(db, command.id, actor_type=actor_type, actor_ref=actor_ref)
    return {"status": "EXIT_AUTHORIZED", "session_id": session.id,
            "actual_duration_seconds": duration_seconds, "calculated_fee": final_fee,
            "additional_amount_charged": amount_due, "barrier_opened": True,
            "session_status": result.get("session_status", "CLOSED"), "gate_command": result,
            "refunds": "Not implemented in the prototype, per the agreed future-scope boundary."}


def access_exit(db: Session, qr_token: str, observed_plate: str, gate_id: str,
                *, actor_type: str = "DEVICE", actor_ref: str = "gate-device") -> dict:
    _lock_write_transaction(db)
    reservation_query = db.query(Reservation).options(joinedload(Reservation.vehicle), joinedload(Reservation.slot)).filter(
        Reservation.qr_token_hash == token_hash(qr_token))
    if db.get_bind().dialect.name != "sqlite":
        reservation_query = reservation_query.with_for_update()
    reservation = reservation_query.first()
    if not reservation:
        _deny(db, 401, "Unknown QR credential", actor_type=actor_type, actor_ref=actor_ref,
              event="EXIT_REJECTED_UNKNOWN_QR", entity_id="unknown")
    session = db.query(ParkingSession).filter(ParkingSession.reservation_id == reservation.id).first()
    if not session:
        _deny(db, 409, "Exit denied because this credential has no active parking session", actor_type=actor_type,
              actor_ref=actor_ref, event="EXIT_REJECTED_NO_SESSION", entity_type="reservation", entity_id=reservation.id)
    return _exit_for_session(db, reservation, session, observed_plate, gate_id, actor_type, actor_ref)


def staff_access_fallback(db: Session, staff_ref: str, direction: str, reservation_id: str,
                          observed_plate: str, gate_id: str, verification_method: str,
                          verification_reference: str, reason: str) -> dict:
    reservation = db.query(Reservation).options(joinedload(Reservation.vehicle), joinedload(Reservation.slot)).filter(
        Reservation.id == reservation_id).first()
    if not reservation:
        raise ParkingError(404, "Reservation not found")
    normalized = normalize_plate(observed_plate)
    if not reservation.vehicle or reservation.vehicle.plate_number != normalized:
        _deny(db, 403, "Staff fallback plate does not match reservation vehicle", actor_type="STAFF",
              actor_ref=staff_ref, event="STAFF_FALLBACK_REJECTED_PLATE", entity_type="reservation",
              entity_id=reservation.id, details={"observed_plate": normalized})
    audit(db, "STAFF", staff_ref, "STAFF_IDENTITY_VERIFICATION_ATTESTED", "reservation", reservation.id,
          {"verification_method": verification_method, "verification_reference": verification_reference,
           "reason": reason, "direction": direction})
    db.commit()
    _lock_write_transaction(db)
    reservation_query = db.query(Reservation).options(joinedload(Reservation.vehicle), joinedload(Reservation.slot)).filter(
        Reservation.id == reservation_id)
    if db.get_bind().dialect.name != "sqlite":
        reservation_query = reservation_query.with_for_update()
    reservation = reservation_query.first()
    if direction == "ENTRY":
        result = _entry_for_reservation(db, reservation, normalized, gate_id, "STAFF", staff_ref)
    else:
        session = db.query(ParkingSession).filter(ParkingSession.reservation_id == reservation.id).first()
        if not session:
            raise ParkingError(409, "There is no parking session for this reservation")
        result = _exit_for_session(db, reservation, session, normalized, gate_id, "STAFF", staff_ref)
    audit(db, "STAFF", staff_ref, "STAFF_ACCESS_FALLBACK_USED", "reservation", reservation.id,
          {"direction": direction, "verification_method": verification_method,
           "verification_reference": verification_reference, "reason": reason})
    db.commit()
    result["staff_fallback"] = True
    return result


def manual_booking(db: Session, staff_ref: str, user_ref: str, plate_number: str,
                   vehicle_type: str, slot_code: str, start_at: datetime, end_at: datetime,
                   provider=None) -> dict:
    plate = normalize_plate(plate_number)
    vehicle = db.query(Vehicle).filter(Vehicle.plate_number == plate, Vehicle.active.is_(True)).first()
    if vehicle and vehicle.user_ref != user_ref:
        raise ParkingError(409, "This vehicle is already registered to a different user reference")
    if not vehicle:
        vehicle = Vehicle(user_ref=user_ref, plate_number=plate, vehicle_type=vehicle_type.strip().upper(), active=True)
        db.add(vehicle)
        db.flush()
        audit(db, "STAFF", staff_ref, "STAFF_MANUAL_VEHICLE_CREATED", "vehicle", vehicle.id,
              {"plate_number": plate, "user_ref": user_ref, "vehicle_type": vehicle_type.strip().upper()})
        db.commit()
        db.refresh(vehicle)
    hold = create_hold(db, user_ref, vehicle.id, slot_code, start_at, end_at, actor_type="STAFF", actor_ref=staff_ref)
    result = complete_booking_payment(db, hold["reservation_id"], user_ref, provider=provider,
                                      actor_type="STAFF", actor_ref=staff_ref)
    audit(db, "STAFF", staff_ref, "STAFF_MANUAL_BOOKING", "reservation", hold["reservation_id"],
          {"user_ref": user_ref, "plate_number": plate, "slot_code": slot_code,
           "payment_status": result["payment_status"]})
    db.commit()
    return {"booking": result, "manual_booking": True,
            "audit_note": "Staff identity, availability check, reservation, and payment result were recorded."}


def _select_reassignment_slot(db: Session, reservation: Reservation, source_slot: ParkingSlot,
                              *, now: datetime) -> ParkingSlot | None:
    requested_features = set(source_slot.features or [])
    candidate_query = db.query(ParkingSlot).filter(
        ParkingSlot.operational_status == "ACTIVE",
        ParkingSlot.vehicle_type == source_slot.vehicle_type,
        ParkingSlot.id != source_slot.id,
    )
    if db.get_bind().dialect.name != "sqlite":
        candidate_query = candidate_query.with_for_update()
    candidates = candidate_query.all()
    available = [slot for slot in candidates if slot_compatible(slot,reservation.vehicle.vehicle_type) and not _slot_conflicts(
        db, slot, reservation.start_at, reservation.end_at,
        exclude_reservation_id=reservation.id, now=now,
        candidate_buffer_minutes=reservation.buffer_minutes_snapshot)]
    if not available:
        return None
    available.sort(key=lambda candidate: (
        0 if set(candidate.features or []) == requested_features else 1,
        -len(set(candidate.features or []) & requested_features),
        len(set(candidate.features or []) ^ requested_features),
        candidate.slot_code,
    ))
    return available[0]


def _reassign_one(db: Session, reservation: Reservation, source_slot: ParkingSlot, now: datetime) -> bool:
    old_slot_id = reservation.slot_id
    candidate = _select_reassignment_slot(db, reservation, source_slot, now=now)
    if not candidate:
        was_pending = reservation.status == "REASSIGNMENT_PENDING"
        reservation.status = "REASSIGNMENT_PENDING"
        message = (f"Reservation {reservation.reservation_code} is awaiting staff reassignment because slot "
                   f"{source_slot.slot_code} is affected by an overstay and no compatible slot is available.")
        alert_once(db, "REASSIGNMENT_REQUIRED", "reservation", reservation.id, message)
        if not was_pending:
            notify(db, reservation.user_ref, "REASSIGNMENT_PENDING", message, reservation.id)
            audit(db, "SYSTEM", "overstay-worker", "REASSIGNMENT_PENDING", "reservation", reservation.id,
                  {"original_slot": source_slot.slot_code})
        return False
    reservation.slot_id = candidate.id
    reservation.status = "CONFIRMED"
    reservation.updated_at = now
    db.add(AssignmentHistory(reservation_id=reservation.id, from_slot_id=old_slot_id,
                            to_slot_id=candidate.id, reason="OVERSTAY_REASSIGNMENT",
                            actor_ref="system:overstay-worker"))
    notify(db, reservation.user_ref, "RESERVATION_SLOT_REASSIGNED",
           f"Reservation {reservation.reservation_code} was moved from slot {source_slot.slot_code} "
           f"to {candidate.slot_code} due to an overstay. Your reservation ID is unchanged.", reservation.id)
    audit(db, "SYSTEM", "overstay-worker", "RESERVATION_SLOT_REASSIGNED", "reservation", reservation.id,
          {"from_slot": source_slot.slot_code, "to_slot": candidate.slot_code})
    # Resolve an open alert if the reservation was previously waiting for staff.
    for alert in db.query(OperationalAlert).filter(
        OperationalAlert.entity_type == "reservation", OperationalAlert.entity_id == reservation.id,
        OperationalAlert.event_type == "REASSIGNMENT_REQUIRED", OperationalAlert.status == "OPEN").all():
        alert.status = "RESOLVED"
        alert.resolved_at = now
    return True


def process_time_events(db: Session, *, now: datetime | None = None) -> dict:
    from .notification_worker import generate_due_notifications, generate_overstay_notice

    _lock_write_transaction(db)
    now = now or utc_now()
    facility = seed_facility(db)
    summary = {"expired_holds": 0, "no_shows": 0, "overstays_marked": 0,
               "reservations_reassigned": 0, "reassignment_pending": 0,
               "reminders_emitted": generate_due_notifications(db, now)}

    stale_hold = (
        Reservation.status == "HELD",
        or_(Reservation.hold_expires_at.is_(None), Reservation.hold_expires_at <= now),
    )
    expired_holds = db.execute(select(
        Reservation.id, Reservation.user_ref, Reservation.reservation_code,
    ).where(*stale_hold)).all()
    for reservation_id, user_ref, code in expired_holds:
        # Recheck the condition in the UPDATE. Only the process that actually
        # transitions the row may emit the audit event or user notification.
        # This also prevents a worker overwriting a concurrent payment/cancel.
        result = db.execute(update(Reservation).where(Reservation.id == reservation_id, *stale_hold).values(
            status="EXPIRED",
            payment_status=case((Reservation.payment_status == "PENDING", "EXPIRED"),
                                else_=Reservation.payment_status),
            updated_at=now,
        ).execution_options(synchronize_session=False))
        if result.rowcount != 1:
            continue
        loaded = db.identity_map.get(db.identity_key(Reservation, reservation_id))
        if loaded is not None:
            db.expire(loaded, ["status", "payment_status", "updated_at"])
        summary["expired_holds"] += 1
        audit(db, "SYSTEM", "parking-worker", "HOLD_EXPIRED", "reservation", reservation_id)
        notify(db, user_ref, "HOLD_EXPIRED",
               f"The 5-minute hold for booking {code} expired. No slot is reserved.", reservation_id)

    no_shows = db.query(Reservation).filter(
        Reservation.status == "CONFIRMED", Reservation.entry_deadline < now).all()
    for reservation in no_shows:
        has_session = db.query(ParkingSession).filter(ParkingSession.reservation_id == reservation.id).first()
        if has_session:
            continue
        reservation.status = "NO_SHOW"
        reservation.updated_at = now
        summary["no_shows"] += 1
        audit(db, "SYSTEM", "parking-worker", "RESERVATION_NO_SHOW", "reservation", reservation.id)
        notify(db, reservation.user_ref, "RESERVATION_NO_SHOW",
               f"Booking {reservation.reservation_code} expired because no entry occurred before the entry deadline.", reservation.id)

    attempted_reassignments: set[str] = set()
    sessions = db.query(ParkingSession).filter(ParkingSession.status.in_(["ACTIVE", "OVERSTAY"])).all()
    for session in sessions:
        reservation = db.query(Reservation).options(joinedload(Reservation.slot)).filter(
            Reservation.id == session.reservation_id).first()
        if not reservation:
            continue
        protected_deadline = _reservation_protected_end(reservation)
        if now < protected_deadline:
            continue
        summary["reminders_emitted"] += generate_overstay_notice(db, reservation, protected_deadline, now)
        if session.status != "OVERSTAY":
            session.status = "OVERSTAY"
            session.updated_at = now
            summary["overstays_marked"] += 1
            audit(db, "SYSTEM", "overstay-worker", "SESSION_OVERSTAY", "session", session.id,
                  {"slot_code": reservation.slot.slot_code, "scheduled_end": iso_utc(reservation.end_at),
                   "protected_end": iso_utc(_reservation_protected_end(reservation))})
            alert_once(db, "SESSION_OVERSTAY", "session", session.id,
                       f"Session {session.id} at slot {reservation.slot.slot_code} exceeded its protected reservation end.")
        # Reassign future and currently due reservations on the blocked slot. Keep IDs unchanged.
        affected = db.query(Reservation).options(joinedload(Reservation.slot)).filter(
            Reservation.slot_id == reservation.slot_id,
            Reservation.id != reservation.id,
            Reservation.status.in_(["CONFIRMED", "REASSIGNMENT_PENDING"]),
            Reservation.end_at > now,
        ).order_by(Reservation.start_at.asc()).all()
        for future in affected:
            attempted_reassignments.add(future.id)
            if db.query(ParkingSession).filter(ParkingSession.reservation_id == future.id).first():
                continue
            source_slot = reservation.slot
            before_slot = future.slot_id
            before_status = future.status
            success = _reassign_one(db, future, source_slot, now)
            if success:
                summary["reservations_reassigned"] += 1
            else:
                summary["reassignment_pending"] += 1
            if success or before_slot != future.slot_id or before_status != future.status:
                db.flush()

    # Retry pending allocations: a slot may have become available since the last pass.
    pending = db.query(Reservation).filter(Reservation.status == "REASSIGNMENT_PENDING",
                                           Reservation.end_at > now).all()
    for reservation in pending:
        if reservation.id in attempted_reassignments:
            continue
        source_slot = db.get(ParkingSlot, reservation.slot_id)
        if not source_slot:
            alert_once(db, "MISSING_SOURCE_SLOT", "reservation", reservation.id,
                       f"Reservation {reservation.id} has a missing source slot; staff intervention required.")
            continue
        # If the original session still has not left, this can be retried; avoid sending duplicates.
        success = _reassign_one(db, reservation, source_slot, now)
        if success:
            summary["reservations_reassigned"] += 1
        else:
            summary["reassignment_pending"] += 1

    db.commit()
    return summary


def create_slots(db: Session, payloads: list[dict], actor_ref: str) -> list[dict]:
    _lock_write_transaction(db)
    codes = [payload["slot_code"].strip().upper() for payload in payloads]
    if len(codes) != len(set(codes)):
        raise ParkingError(422, "Slot codes must be unique within the batch")
    existing = db.query(ParkingSlot.slot_code).filter(ParkingSlot.slot_code.in_(codes)).first()
    if existing:
        raise ParkingError(409, f"Slot {existing[0]} already exists")
    slots = [
        ParkingSlot(slot_code=code, floor=payload.get("floor", "G"), zone=payload.get("zone", "A"),
                    vehicle_type=payload.get("vehicle_type", "CAR"),
                    operational_status=payload.get("operational_status", "ACTIVE"),
                    features=payload.get("features", []), price_per_hour=payload.get("price_per_hour"))
        for code, payload in zip(codes, payloads)
    ]
    db.add_all(slots)
    try:
        db.flush()
        for slot in slots:
            audit(db, "STAFF", actor_ref, "SLOT_CREATED", "slot", slot.id, {"slot_code": slot.slot_code})
        result = [_serialize_slot(slot) for slot in slots]
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ParkingError(409, "A slot in the batch already exists") from exc
    return result


def create_slot(db: Session, payload: dict, actor_ref: str) -> dict:
    return create_slots(db, [payload], actor_ref)[0]


def update_slot(db: Session, slot_code: str, changes: dict, actor_ref: str) -> dict:
    lookup = db.query(ParkingSlot).filter(ParkingSlot.slot_code == slot_code.strip().upper())
    if db.get_bind().dialect.name != "sqlite":
        lookup = lookup.with_for_update()
    slot = lookup.first()
    if not slot:
        raise ParkingError(404, "Slot not found")
    _lock_for_slot_transaction(db, slot)
    slot = db.query(ParkingSlot).filter(ParkingSlot.id == slot.id).first()
    disruptive_fields = {"floor", "zone", "vehicle_type", "operational_status", "features"}
    if disruptive_fields.intersection(changes):
        now = utc_now()
        reservations = db.query(Reservation).filter(
            Reservation.slot_id == slot.id,
            Reservation.status.in_(BLOCKING_RESERVATION_STATUSES),
        ).all()
        for reservation in reservations:
            if reservation.status == "HELD" and (
                reservation.hold_expires_at is None or reservation.hold_expires_at <= now
            ):
                continue
            if reservation.status == "REASSIGNMENT_PENDING" or _reservation_protected_end(reservation) > now:
                raise ParkingError(409, "Cannot change slot identity/features while a live or future reservation depends on it")
        active = db.query(ParkingSession).join(Reservation).filter(
            Reservation.slot_id == slot.id, ParkingSession.status.in_(ACTIVE_SESSION_STATUSES)).first()
        if active:
            raise ParkingError(409, "Cannot change slot identity/features while a parking session is active")
    old = {k: getattr(slot, k) for k in changes}
    for key, value in changes.items():
        setattr(slot, key, value)
    audit(db, "STAFF", actor_ref, "SLOT_UPDATED", "slot", slot.id, {"old": old, "new": changes})
    db.commit()
    db.refresh(slot)
    return _serialize_slot(slot)


def staff_assign_pending_reservation(db: Session, reservation_id: str, slot_code: str,
                                     staff_ref: str, reason: str) -> dict:
    _lock_write_transaction(db)
    reservation_query = db.query(Reservation).options(joinedload(Reservation.slot), joinedload(Reservation.vehicle)).filter(
        Reservation.id == reservation_id)
    if db.get_bind().dialect.name != "sqlite":
        reservation_query = reservation_query.with_for_update()
    reservation = reservation_query.first()
    if not reservation or reservation.status != "REASSIGNMENT_PENDING":
        raise ParkingError(404, "Pending reassignment not found")
    target_query = db.query(ParkingSlot).filter(ParkingSlot.slot_code == slot_code.strip().upper())
    if db.get_bind().dialect.name != "sqlite":
        target_query = target_query.with_for_update()
    target = target_query.first()
    if not target or target.operational_status != "ACTIVE":
        raise ParkingError(404, "Target slot not found or not active")
    if not slot_compatible(target,reservation.vehicle.vehicle_type):
        raise ParkingError(409, "Target slot does not support the registered vehicle type")
    if _slot_conflicts(db, target, reservation.start_at, reservation.end_at,
                       exclude_reservation_id=reservation.id,
                       candidate_buffer_minutes=reservation.buffer_minutes_snapshot):
        raise ParkingError(409, "Target slot is not available for the reservation interval")
    old = reservation.slot
    reservation.slot_id = target.id
    reservation.status = "CONFIRMED"
    reservation.updated_at = utc_now()
    db.add(AssignmentHistory(reservation_id=reservation.id, from_slot_id=old.id, to_slot_id=target.id,
                            reason="STAFF_MANUAL_REASSIGNMENT: " + reason, actor_ref=staff_ref))
    notify(db, reservation.user_ref, "RESERVATION_SLOT_REASSIGNED",
           f"Staff reassigned reservation {reservation.reservation_code} from {old.slot_code} to {target.slot_code}.", reservation.id)
    for alert in db.query(OperationalAlert).filter(
        OperationalAlert.entity_type == "reservation", OperationalAlert.entity_id == reservation.id,
        OperationalAlert.event_type == "REASSIGNMENT_REQUIRED", OperationalAlert.status == "OPEN").all():
        alert.status = "RESOLVED"
        alert.resolved_at = utc_now()
    audit(db, "STAFF", staff_ref, "STAFF_REASSIGNED_RESERVATION", "reservation", reservation.id,
          {"from_slot": old.slot_code, "to_slot": target.slot_code, "reason": reason})
    db.commit()
    return _serialize_reservation(db, reservation)


def retry_failed_gate_command(db: Session, command_id: str, staff_ref: str) -> dict:
    command = db.get(GateCommand, command_id)
    if not command or command.status not in {"FAILED", "QUEUED"}:
        raise ParkingError(404, "Retryable gate command not found")
    if command.direction == "EXIT":
        raise ParkingError(409, "Exit retries must go through /staff/access-fallback so the current fee and vehicle plate are revalidated")
    if command.status == "FAILED":
        session = db.get(ParkingSession, command.session_id)
        if not session:
            raise ParkingError(404, "Parking session not found")
        command = _new_gate_command(db, session, command.direction, command.gate_id)
        db.commit()
    audit(db, "STAFF", staff_ref, "GATE_COMMAND_RETRY_REQUESTED", "gate_command", command.id)
    db.commit()
    return _dispatch_gate_command(db, command.id, actor_type="STAFF", actor_ref=staff_ref)
