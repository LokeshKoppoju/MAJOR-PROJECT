"""Live gateway-to-PMS check; test services explicitly simulate payments."""
from datetime import datetime, timedelta, timezone
from test_cross_module_e2e import client, payment, vehicle


def test_confirmed_sandbox_cancellation_uses_owned_signed_receipt(client):
    pid='PARK-001'
    start=datetime.now(timezone.utc)+timedelta(hours=3)
    end=start+timedelta(minutes=40)
    v=vehicle(client)
    available=client.get('/api/availability',params={'parking_id':pid,'start_at':start.isoformat(),
                'end_at':end.isoformat(),'vehicle_type':'CAR'})
    assert available.status_code==200
    slots=available.json()['slots']
    assert slots
    proposed=client.post('/api/bookings/review',json={'parking_id':pid,'vehicle_id':v['vehicle_id'],
                         'slot_code':slots[0]['slot_code'],'start_at':start.isoformat(),'end_at':end.isoformat()})
    assert proposed.status_code==200,proposed.text
    held=client.post('/api/bookings/confirm',json={'receipt':proposed.json()['receipt']})
    assert held.status_code==200,held.text
    rid=held.json()['reservation_id'];qr=payment(client,rid)
    resource='/api/bookings/'+rid
    preview=client.post(resource+'/cancel/review')
    assert preview.status_code==200,preview.text
    data=preview.json();quote=data['preview']['cancellation']
    assert quote['cancellation_type']=='SANDBOX_REFUND' and quote['refund_amount_minor']>0
    assert client.get(resource).json()['status']=='CONFIRMED'
    assert client.post(resource+'/cancel',json={'receipt':data['receipt']+'invalid'}).status_code==403
    committed=client.post(resource+'/cancel',json={'receipt':data['receipt']})
    assert committed.status_code==200,committed.text
    assert committed.json()['refund_status']=='SIMULATED_REFUND_RECORDED'
    assert committed.json()['refund_amount_minor']==quote['refund_amount_minor']
    assert client.get(resource).json()['payment_status']=='SANDBOX_REFUNDED'
    assert client.post(resource+'/cancel',json={'receipt':data['receipt']}).status_code==409
    assert client.post('/api/credentials/qr',json={'qr_token':qr}).status_code==403
