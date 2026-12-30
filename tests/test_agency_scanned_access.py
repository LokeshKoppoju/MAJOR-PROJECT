"""Agency scanner → gateway → enrolled PMS → signed PAC simulator contract."""
from datetime import datetime, timedelta, timezone

from test_cross_module_e2e import client, payment, vehicle
from test_master_workflows import ensure_assigned_admin, platform_admin, provision


def test_agency_scan_entry_exit_scoped_and_replay_safe(client,platform_admin):
    pid='PARK-002'
    # Use the alternate facility: the selected agency must not act on PARK-001.
    staff=provision('agency',ensure_assigned_admin(platform_admin,pid),staff_role='attendant')
    try:
        path='/api/agency/facilities/'+pid
        routes=staff.get(path+'/reconciliation')
        assert routes.status_code==200,routes.text
        assert {g['gate_id'] for g in routes.json()['gate_routes']}=={'demo2-entry','demo2-exit'}
        v=vehicle(client)
        a=datetime.now(timezone.utc)+timedelta(minutes=3)
        b=a+timedelta(minutes=35)
        availability=client.get('/api/availability',params={'parking_id':pid,'vehicle_type':'CAR',
                                                            'start_at':a.isoformat(),'end_at':b.isoformat()})
        assert availability.status_code==200,availability.text
        slots=availability.json()['slots']
        assert slots,'Expected at least one available seeded slot for agency scan verification'
        review=client.post('/api/bookings/review',json={'parking_id':pid,'vehicle_id':v['vehicle_id'],
                           'slot_code':slots[0]['slot_code'],'start_at':a.isoformat(),'end_at':b.isoformat()})
        assert review.status_code==200,review.text
        held=client.post('/api/bookings/confirm',json={'receipt':review.json()['receipt']})
        assert held.status_code==200,held.text
        rid=held.json()['reservation_id']
        token=payment(client,rid)
        entry={'qr_token':token,'observed_plate':v['plate_number'],'direction':'ENTRY','gate_id':'demo2-entry'}
        preview=staff.post(path+'/credential-check',json={'qr_token':token})
        assert preview.status_code==200,preview.text
        assert preview.json()['reservation_id']==rid and 'vehicle_plate' not in preview.json()
        assert client.get('/api/bookings/'+rid).json()['session'] is None
        assert client.post(path+'/scanned-access',json=entry).status_code==403
        assert staff.post('/api/agency/facilities/PARK-001/scanned-access',json=entry).status_code==403
        assert staff.post(path+'/scanned-access',json={**entry,'gate_id':'demo-entry'}).status_code==403
        assert staff.post(path+'/scanned-access',json={**entry,'observed_plate':'WRONG1234'}).status_code==403
        assert staff.post(path+'/scanned-access',json={**entry,'gate_id':'demo2-exit'}).status_code==403
        exit_payload={**entry,'direction':'EXIT','gate_id':'demo2-exit'}
        assert staff.post(path+'/scanned-access',json=exit_payload).status_code==409
        response=staff.post(path+'/scanned-access',json=entry)
        assert response.status_code==200,response.text
        assert response.json()['pac_acknowledged'] is True and response.json()['simulator'] is True
        assert client.get('/api/bookings/'+rid).json()['session']['status']=='ACTIVE'
        replay=staff.post(path+'/scanned-access',json=entry)
        assert replay.status_code in (200,409),replay.text
        if replay.status_code==200:
            assert replay.json()['pac_acknowledged'] is False
        response=staff.post(path+'/scanned-access',json=exit_payload)
        assert response.status_code==200,response.text
        assert response.json()['pac_acknowledged'] is True
        assert client.get('/api/bookings/'+rid).json()['status']=='COMPLETED'
        assert staff.post(path+'/scanned-access',json=exit_payload).status_code==409
    finally:
        staff.close()
