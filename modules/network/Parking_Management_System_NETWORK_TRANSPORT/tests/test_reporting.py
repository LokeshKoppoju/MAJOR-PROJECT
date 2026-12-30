from datetime import datetime, timedelta, timezone
from app.database import SessionLocal
from app.models import Payment
from .conftest import auth


def test_operations_report_aggregates_real_reservation_and_payment(client, helpers):
    helpers['create_slot']('REPORT1', price=55.51)
    vehicle = helpers['create_vehicle']()
    now = datetime.now(timezone.utc)
    start = now + timedelta(minutes=5)
    hold, _ = helpers['hold_and_pay']('customer-1', vehicle, 'REPORT1', start, start + timedelta(hours=1))
    with SessionLocal() as db:
        # Add two independent simulated attempts: one succeeds, one fails.
        rid = hold['reservation_id']
        db.add_all([Payment(reservation_id=rid,idempotency_key='rpt-one',amount=0.1,status='SUCCEEDED'),
                    Payment(reservation_id=rid,idempotency_key='rpt-two',amount=1000,status='FAILED')])
        db.commit()
    today = now.date().isoformat()
    path = '/staff/reports/operations'
    params = {'start': today, 'end': today}
    assert client.get(path, params=params, headers=auth()).status_code == 403
    res = client.get(path, params=params, headers=auth('staff-1','STAFF'))
    assert res.status_code == 200, res.text
    report = res.json()
    assert report['payments_mode'] == 'SANDBOX'
    assert report['snapshot']['reservation_statuses']['CONFIRMED'] == 1
    assert report['days'] == [{'date': today, 'reservations_created': 1,
                               'reservations_now_cancelled': 0, 'entries': 0, 'exits': 0,
                               'payments_succeeded': 2, 'payments_failed': 1, 'payments_pending': 0,
                               'sandbox_gross_minor': 5561}]
    assert rid not in res.text
    assert client.get(path, params={'start':'2024-01-01','end':today},
                      headers=auth('staff-1','STAFF')).status_code == 422
