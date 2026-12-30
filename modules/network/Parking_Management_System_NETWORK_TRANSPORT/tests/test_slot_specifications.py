from datetime import datetime,timedelta,timezone
from .conftest import auth

STAFF=auth('manager','STAFF')
def spec():
    return {'dimensions':{'length_m':5.2,'width_m':2.6,'height_m':2.2},
            'vehicle_envelopes':{'CAR':{'length_m':4.8,'width_m':2.4,'height_m':2.0},'SUV':{'length_m':5.5,'width_m':2.5,'height_m':2.1}},
            'charger':{'charger_type':'AC','connector':'Type 2','power_kw':7.4,'price_per_kwh':15,'status':'AVAILABLE'}}
def interval():
    a=datetime.now(timezone.utc)+timedelta(hours=3)
    return {'start_at':a.isoformat(),'end_at':(a+timedelta(hours=1)).isoformat()}

def test_dimensions_and_charger_checked_for_availability_and_hold(client,helpers):
    helpers['create_slot']('SIZE01',features=['EV'])
    r=client.put('/slots/SIZE01/specification',json=spec(),headers=STAFF)
    assert r.status_code==200,r.text
    query=interval()
    assert client.get('/availability',params={**query,'vehicle_type':'CAR','features':'EV'},headers=auth()).json()['slots']
    assert not client.get('/availability',params={**query,'vehicle_type':'SUV'},headers=auth()).json()['slots']
    suv=helpers['create_vehicle'](plate='TS09SUV0001',vehicle_type='SUV')
    response=client.post('/reservations/hold',json={**query,'slot_code':'SIZE01','vehicle_id':suv['vehicle_id']},headers=auth())
    assert response.status_code==409,response.text
    response=client.patch('/slots/SIZE01/charger-status',json={'status':'OFFLINE'},headers=STAFF)
    assert response.status_code==200,response.text
    assert not client.get('/availability',params={**query,'vehicle_type':'CAR','features':'EV'},headers=auth()).json()['slots']
    assert client.get('/availability',params={**query,'vehicle_type':'CAR'},headers=auth()).json()['slots']
    layout=client.get('/layout',params={**query,'vehicle_type':'CAR'},headers=auth())
    assert layout.status_code==200,layout.text
    assert layout.json()['slots'][0]['charger']['status']=='OFFLINE'

def test_reserved_specs_cannot_change_and_customer_cannot_edit(client,helpers):
    helpers['create_slot']('SIZE02',features=['EV'])
    assert client.put('/slots/SIZE02/specification',json=spec(),headers=auth()).status_code==403
    assert client.put('/slots/SIZE02/specification',json=spec(),headers=STAFF).status_code==200
    car=helpers['create_vehicle']()
    r=client.post('/reservations/hold',json={**interval(),'slot_code':'SIZE02','vehicle_id':car['vehicle_id']},headers=auth())
    assert r.status_code==201,r.text
    assert client.put('/slots/SIZE02/specification',json=spec(),headers=STAFF).status_code==409
    assert client.patch('/slots/SIZE02/charger-status',json={'status':'OFFLINE'},headers=STAFF).status_code==200
    assert client.patch('/slots/SIZE02/charger-status',json={'status':'AVAILABLE'},headers=auth()).status_code==403

def test_invalid_specification_and_legacy_slot(client,helpers):
    helpers['create_slot']('LEGACY')
    payload=spec();payload['dimensions']['width_m']=-1
    assert client.put('/slots/LEGACY/specification',json=payload,headers=STAFF).status_code==422
    payload=spec();payload['vehicle_envelopes']={}
    assert client.put('/slots/LEGACY/specification',json=payload,headers=STAFF).status_code==422
    assert client.put('/slots/LEGACY/specification',json=spec(),headers=STAFF).status_code==422
    rows=client.get('/slots',headers=auth()).json()['slots']
    assert rows[0]['dimensions'] is None and rows[0]['charger'] is None
