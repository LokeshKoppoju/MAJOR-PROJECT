"""Privacy-preserving reports from the authoritative facility database."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session
from .config import settings
from .database import get_db
from .models import ParkingSession, ParkingSlot, Payment, Reservation
from .security import require_roles

router = APIRouter()
COUNTS = ('reservations_created', 'reservations_now_cancelled', 'entries', 'exits',
          'payments_succeeded', 'payments_failed', 'payments_pending', 'sandbox_gross_minor')


@router.get('/staff/reports/operations', dependencies=[Depends(require_roles('STAFF', 'ADMIN'))])
def operations_report(start: date, end: date, db: Session = Depends(get_db)):
    if not 0 <= (end - start).days <= 365 or end == date.max:
        raise HTTPException(422, 'Select an inclusive period of up to 366 days')
    lower = datetime.combine(start, time.min)
    upper = datetime.combine(end + timedelta(days=1), time.min)
    rows = {}
    def row(day):
        return rows.setdefault(day, dict.fromkeys(COUNTS, 0))

    observed_reservation = ~Reservation.reservation_code.like('DEMO-%')
    reservation_day = func.date(Reservation.created_at)
    for day, status, count in (db.query(reservation_day, Reservation.status, func.count())
            .filter(observed_reservation, Reservation.created_at >= lower, Reservation.created_at < upper)
            .group_by(reservation_day, Reservation.status)):
        row(day)['reservations_created'] += count
        if status == 'CANCELLED':
            row(day)['reservations_now_cancelled'] += count

    for column, key in [(ParkingSession.entry_at, 'entries'), (ParkingSession.exit_at, 'exits')]:
        day_column = func.date(column)
        for day, count in (db.query(day_column, func.count())
                .join(Reservation, Reservation.id == ParkingSession.reservation_id)
                .filter(observed_reservation, column >= lower, column < upper).group_by(day_column)):
            row(day)[key] += count

    payment_day = func.date(Payment.created_at)
    for day, status, count in (db.query(payment_day, Payment.status, func.count())
            .join(Reservation, Reservation.id == Payment.reservation_id)
            .filter(observed_reservation, Payment.created_at >= lower, Payment.created_at < upper, Payment.purpose != 'SANDBOX_REFUND')
            .group_by(payment_day, Payment.status)):
        row(day)['payments_' + status.lower()] += count
    # Convert each monetary row before summing to avoid float aggregation drift.
    for day, amount in (db.query(payment_day, Payment.amount)
            .join(Reservation, Reservation.id == Payment.reservation_id)
            .filter(observed_reservation, Payment.created_at >= lower, Payment.created_at < upper,
                    Payment.status == 'SUCCEEDED', Payment.purpose != 'SANDBOX_REFUND').yield_per(500)):
        row(day)['sandbox_gross_minor'] += int((Decimal(str(amount)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    snapshot = {
        'slot_operational_statuses': dict(db.query(ParkingSlot.operational_status, func.count()).group_by(ParkingSlot.operational_status)),
        'reservation_statuses': dict(db.query(Reservation.status, func.count()).filter(observed_reservation).group_by(Reservation.status)),
        'session_statuses': dict(db.query(ParkingSession.status, func.count()).join(Reservation, Reservation.id == ParkingSession.reservation_id).filter(observed_reservation).group_by(ParkingSession.status)),
    }
    return {'facility_id': settings.facility_id, 'start': start.isoformat(), 'end': end.isoformat(),
            'currency': 'INR', 'payments_mode': 'SANDBOX', 'snapshot': snapshot,
            'days': [{'date': day, **counts} for day, counts in sorted(rows.items())]}
