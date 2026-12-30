"""Additional live gateway/PMS/PAC end-to-end regression.
Requires services started by scripts/launch_test_services.py.
"""
import uuid
from datetime import datetime,timedelta,timezone
import httpx

def test_booking_through_pms():
    with httpx.Client(base_url='http://127.0.0.1:8000',timeout=20) as c:
        email='demo'+uuid.uuid4().hex[:10]+'@test.invalid';pw='SecureDemoPassword123!'
        assert c.post('/api/register',json={'email':email,'password':pw}).status_code==200
        login=c.post('/api/login',json={'email':email,'password':pw})
        assert login.status_code==200
        c.headers['X-CSRF-Token']=login.json()['csrf_token']
        assert c.get('/api/me').status_code==200
        assert c.get('/api/facility').status_code==200
        v=c.post('/api/vehicles',json={'plate_number':'TS'+uuid.uuid4().hex[:10],'vehicle_type':'CAR'})
        assert v.status_code==200,v.text
        plate=v.json()['plate_number'];vehicle_id=v.json()['vehicle_id']
        start=(datetime.now(timezone.utc)+timedelta(minutes=5)).replace(microsecond=0)
        end=start+timedelta(minutes=30)
        args={'start_at':start.isoformat(),'end_at':end.isoformat(),'vehicle_type':'CAR'}
        slots=c.get('/api/availability',params=args)
        assert slots.status_code==200,slots.text
        assert slots.json()['slots']
        p={'vehicle_id':vehicle_id,'slot_code':slots.json()['slots'][-1]['slot_code'],
           'start_at':start.isoformat(),'end_at':end.isoformat()}
        review=c.post('/api/bookings/review',json=p)
        assert review.status_code==200,review.text
        receipt=review.json()['receipt']
        r=c.post('/api/bookings/confirm',json={'receipt':receipt})
        assert r.status_code==200,r.text
        rid=r.json()['reservation_id']
        assert c.post('/api/bookings/confirm',json={'receipt':receipt}).status_code==409
        assert c.get('/api/bookings/'+rid).status_code==200
        payreview=c.post('/api/bookings/'+rid+'/pay/review')
        assert payreview.status_code==200,payreview.text
        payment=c.post('/api/bookings/'+rid+'/pay',json={'receipt':payreview.json()['receipt']})
        assert payment.status_code==200,payment.text
        token=payment.json()['qr_token']
        entry=c.post('/api/gate/entry',json={'qr_token':token,'observed_plate':plate,'gate_id':'demo-entry'})
        assert entry.status_code==200,entry.text
        assert entry.json()['pac_acknowledged'] is True
        quote=c.get('/api/bookings/'+rid+'/exit-quote')
        assert quote.status_code==200,quote.text
        assert quote.json()['estimated_outstanding']>=0
        assert quote.json()['currency']=='INR'
        duplicate=c.post('/api/gate/entry',json={'qr_token':token,'observed_plate':plate,'gate_id':'demo-entry'})
        assert duplicate.status_code in (200,409)
        if duplicate.status_code==200:assert not duplicate.json()['barrier_opened']
        exit=c.post('/api/gate/exit',json={'qr_token':token,'observed_plate':plate,'gate_id':'demo-exit'})
        assert exit.status_code==200,exit.text
        assert exit.json()['pac_acknowledged'] is True
        assert c.get('/api/bookings/'+rid).json()['status']=='COMPLETED'
        assert c.get('/api/bookings').status_code==200
        assert c.post('/api/logout').status_code==200
        assert c.get('/api/me').status_code==401
