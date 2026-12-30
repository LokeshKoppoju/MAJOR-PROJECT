from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from app import sandbox_refunds
from app.database import SessionLocal
from app.models import ParkingSession, Payment, Reservation
from .conftest import auth


def paid_fixture(helpers):
    slot = helpers['create_slot']('D-190')
    vehicle = helpers['create_vehicle']('refundable-customer', 'TS07RF1234')
    start = datetime.now(timezone.utc) + timedelta(hours=1)
    hold, paid = helpers['hold_and_pay']('refundable-customer', vehicle, slot['slot_code'], start, start + timedelta(hours=1))
    return hold['reservation_id'], paid['qr_token']


def test_disabled_refunds_reject_and_leave_booking_intact(client,helpers,monkeypatch):
    monkeypatch.setattr(sandbox_refunds,'settings',replace(sandbox_refunds.settings,enable_sandbox_refunds=False))
    rid, _ = paid_fixture(helpers)
    headers=auth('refundable-customer')
    quote=client.get(f'/reservations/{rid}/cancel/preview',headers=headers)
    assert quote.status_code==200 and not quote.json()['can_cancel']
    assert client.post(f'/reservations/{rid}/cancel',headers=headers).status_code==409
    with SessionLocal() as db:
        assert db.get(Reservation,rid).status=='CONFIRMED'
        assert not db.query(Payment).filter(Payment.purpose==sandbox_refunds.REFUND).count()


def test_paid_refund_is_scoped_atomic_repeat_safe_and_revokes_qr(client,helpers,monkeypatch):
    monkeypatch.setattr(sandbox_refunds,'settings',replace(sandbox_refunds.settings,enable_sandbox_refunds=True))
    rid, raw_qr=paid_fixture(helpers)
    assert raw_qr
    path=f'/reservations/{rid}/cancel'
    headers=auth('refundable-customer')
    assert client.post(path,headers=auth('other-customer')).status_code==404
    quote=client.get(path+'/preview',headers=headers).json()
    assert quote['can_cancel'] and quote['refund_amount_minor']>0
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(lambda _:client.post(path,headers=headers),range(2)))
    for response in responses:
        assert response.status_code==200,response.text
        assert response.json()['refund_status']=='SIMULATED_REFUND_RECORDED'
        assert response.json()['refund_amount_minor']==quote['refund_amount_minor']
    with SessionLocal() as db:
        booking=db.get(Reservation,rid)
        assert (booking.status,booking.payment_status,booking.qr_token_hash)==('CANCELLED','SANDBOX_REFUNDED',None)
        payments=db.query(Payment).filter(Payment.reservation_id==rid).all()
        assert sorted(x.purpose for x in payments)==['BOOKING','SANDBOX_REFUND']
        assert len({x.amount for x in payments})==1


def test_any_entry_attempt_blocks_refund(client,helpers,monkeypatch):
    monkeypatch.setattr(sandbox_refunds,'settings',replace(sandbox_refunds.settings,enable_sandbox_refunds=True))
    rid,_=paid_fixture(helpers)
    with SessionLocal.begin() as db:
        db.add(ParkingSession(reservation_id=rid,status='ENTRY_PENDING'))
    path=f'/reservations/{rid}/cancel'
    headers=auth('refundable-customer')
    assert not client.get(path+'/preview',headers=headers).json()['can_cancel']
    assert client.post(path,headers=headers).status_code==409
