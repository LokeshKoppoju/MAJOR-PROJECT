"""Persistent in-app reminders derived from the authoritative PMS clock/state."""

from datetime import timedelta

from sqlalchemy import exists, select

from ..models import Notification, NotificationDeliveryKey, ParkingSession, Reservation


def _utc_text(value):
    return value.isoformat(timespec="seconds") + "Z"


def deliver_once(db, reservation, event_type, deadline, message, now):
    # Two maintenance processes must not publish the same event. The key and
    # notification commit (or roll back) together in the existing worker transaction.
    key = f"{reservation.id}:{event_type}:{deadline.isoformat(timespec='microseconds')}"
    values = {"key": key, "reservation_id": reservation.id}
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    elif dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.exc import IntegrityError

        # Flush pending unrelated mutations outside the savepoint. Never mask
        # their errors as a duplicate delivery.
        db.flush()
        try:
            with db.begin_nested():
                db.add(NotificationDeliveryKey(**values))
                db.flush()
        except IntegrityError:
            if db.get(NotificationDeliveryKey, key) is None:
                raise
            return 0
        inserted = True
    if dialect in {"sqlite", "postgresql"}:
        result = db.execute(insert(NotificationDeliveryKey.__table__).values(**values)
                            .on_conflict_do_nothing(index_elements=["key"]))
        inserted = (result.rowcount == 1)
    if inserted:
        db.add(Notification(user_ref=reservation.user_ref, reservation_id=reservation.id,
                            event_type=event_type, message=message, created_at=now))
    return int(inserted)


def generate_due_notifications(db, now):
    count = 0
    hold = db.scalars(select(Reservation).where(
        Reservation.status == "HELD", Reservation.hold_expires_at > now,
        Reservation.hold_expires_at <= now + timedelta(seconds=90),
    ))
    for r in hold:
        count += deliver_once(db, r, "HOLD_EXPIRING", r.hold_expires_at,
                              f"Booking {r.reservation_code}: unpaid hold deadline {_utc_text(r.hold_expires_at)}.", now)

    arriving = db.scalars(select(Reservation).where(
        Reservation.status == "CONFIRMED", Reservation.payment_status == "SUCCEEDED",
        Reservation.start_at > now, Reservation.start_at <= now + timedelta(minutes=15),
        Reservation.entry_deadline >= now,
        ~exists().where(ParkingSession.reservation_id == Reservation.id),
    ))
    for r in arriving:
        count += deliver_once(db, r, "BOOKING_STARTING", r.start_at,
                              f"Booking {r.reservation_code}: scheduled arrival {_utc_text(r.start_at)}. Have your access pass ready.", now)

    departing = db.scalars(select(Reservation).join(
        ParkingSession, ParkingSession.reservation_id == Reservation.id,
    ).where(
        ParkingSession.status == "ACTIVE", Reservation.end_at > now,
        Reservation.end_at <= now + timedelta(minutes=10),
    ))
    for r in departing:
        count += deliver_once(db, r, "SESSION_ENDING", r.end_at,
                              f"Booking {r.reservation_code}: scheduled parking end {_utc_text(r.end_at)}.", now)
    return count


def generate_overstay_notice(db, reservation, protected_end, now):
    return deliver_once(
        db, reservation, "SESSION_OVERSTAY", protected_end,
        f"Booking {reservation.reservation_code} exceeded the parking grace period at {_utc_text(protected_end)}. "
        "Check your booking for any applicable exit charge.",
        now,
    )
