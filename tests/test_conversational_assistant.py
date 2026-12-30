"""Live HTTP conversational workflow using actual Network, PMS, Safety and gateway."""
import uuid
import pytest
from test_cross_module_e2e import client,vehicle


def say(c,text=None,action=None,value=None,conversation_id=None):
    payload={'text':text or ''}
    if action:payload['action']=action
    if value is not None:payload['value']=value
    if conversation_id:payload['conversation_id']=conversation_id
    result=c.post('/api/assistant/chat',json=payload)
    assert result.status_code==200,result.text
    return result.json()


def test_followup_read_only_to_safety_to_pms_then_confirm_and_reject(client):
    v=vehicle(client)
    one=say(client,'Find parking in Hyderabad tomorrow evening')
    cid=one['conversation_id']
    assert one['status']=='COLLECTING_INFORMATION' and 'time' in one['message']
    two=say(client,'Around 6 PM',conversation_id=cid)
    assert two['conversation_id']==cid and 'long' in two['message']
    three=say(client,'Two hours',conversation_id=cid)
    assert 'vehicle' in three['message']
    four=say(client,'Car',conversation_id=cid)
    assert four['status']=='AWAITING_SELECTION' and four['cards']
    assert all(x['kind']=='facility' and x['id'].startswith('PARK-') for x in four['cards'])
    state=client.get('/api/assistant/chat').json()
    assert state['conversation_id']==cid and len(state['messages'])>=8
    location=state['cards'][0]['id']
    slots=say(client,action='select_facility',value=location,conversation_id=cid)
    assert slots['status']=='SLOTS_AVAILABLE' and slots['cards']
    assert all(x['kind']=='slot' for x in slots['cards'])
    selection=say(client,action='select_slot',value=slots['cards'][0]['id'],conversation_id=cid)
    assert selection['status']=='AWAITING_CONFIRMATION'
    assert selection['confirmation']['tool']=='create_hold'
    before=client.get('/api/bookings').json()['reservations']
    assert not before
    rejected=client.post('/api/assistant/chat/reject',json={'receipt':selection['confirmation']['receipt']})
    assert rejected.status_code==200,rejected.text
    assert client.post('/api/assistant/chat/confirm',json={'receipt':selection['confirmation']['receipt']}).status_code==409
    selection2=say(client,action='select_slot',value=slots['cards'][0]['id'],conversation_id=cid)
    receipt=selection2['confirmation']['receipt']
    confirmed=client.post('/api/assistant/chat/confirm',json={'receipt':receipt})
    assert confirmed.status_code==200,confirmed.text
    assert confirmed.json()['status']=='COMPLETED'
    assert 'reservation_id' in confirmed.json()['verified_result']
    rid=confirmed.json()['verified_result']['reservation_id']
    assert client.get('/api/bookings/'+rid).status_code==200
    assert client.post('/api/assistant/chat/confirm',json={'receipt':receipt}).status_code==409
    paid_preview=say(client,action='pay_booking')
    assert paid_preview['status']=='AWAITING_CONFIRMATION'
    assert paid_preview['confirmation']['tool']=='confirm_booking'
    assert client.get('/api/bookings/'+rid).json()['status']=='HELD'
    paid=client.post('/api/assistant/chat/confirm',json={'receipt':paid_preview['confirmation']['receipt']})
    assert paid.status_code==200,paid.text
    assert paid.json()['verified_result']['payment_status']=='SUCCEEDED'
    assert paid.json()['verified_result']['qr_token']
    assert client.post('/api/assistant/chat/confirm',json={'receipt':paid_preview['confirmation']['receipt']}).status_code==409
    reset=say(client,action='new')
    assert reset['conversation_id']!=cid and not reset['messages']
    assert client.get('/api/bookings/'+rid).status_code==200


def test_conversation_id_session_and_slot_validation(client):
    state=client.get('/api/assistant/chat').json()
    assert client.post('/api/assistant/chat',json={'text':'hi','conversation_id':uuid.uuid4().hex}).status_code==409
    assert client.post('/api/assistant/chat',json={'action':'select_facility','value':'PARK-001'}).status_code==422
    assert client.post('/api/assistant/chat',json={'action':'share_location','value':'999,900'}).status_code==422
    initial=say(client,'Find parking near my office tomorrow evening')
    assert 'area' in initial['message'].lower() and not initial['cards']
    current=say(client,'Use my current location')
    assert 'permission' in current['message'].lower()
    owner=say(client,action='share_location',value='17.4408,78.3489')
    assert 'time' in owner['message'].lower()


def test_client_has_no_access_to_another_conversation(client):
    first=say(client,'Find parking tomorrow')
    with type(client)(base_url='http://127.0.0.1:8000',timeout=15) as other:
        email='isolated-'+uuid.uuid4().hex+'@example.invalid'; password='SecureCrossUserPassword!2026'
        assert other.post('/api/register',json={'email':email,'password':password}).status_code==200
        l=other.post('/api/login',json={'email':email,'password':password})
        other.headers['X-CSRF-Token']=l.json()['csrf_token']
        assert other.get('/api/assistant/chat').json()['conversation_id']!=first['conversation_id']
        assert other.post('/api/assistant/chat',json={'text':'Hi','conversation_id':first['conversation_id']}).status_code==409


def test_no_implicit_booking_consent(client):
    v=vehicle(client)
    a=say(client,'Find parking in Hyderabad tomorrow at 6 PM for two hours for a car')
    assert a['status']=='AWAITING_SELECTION' and a['cards']
    b=say(client,action='select_facility',value=a['cards'][0]['id'])
    assert b['cards']
    c=say(client,action='select_slot',value=b['cards'][0]['id'])
    assert c['status']=='AWAITING_CONFIRMATION'
    assert client.get('/api/bookings').json()['reservations']==[]
    # Reset must revoke the old receipt, not just hide it in the UI.
    say(client,action='new')
    assert client.post('/api/assistant/execute',json={'receipt':c['confirmation']['receipt']}).status_code==409


def test_feature_constraints_through_network_and_authoritative_pms(client):
    vehicle(client)
    first=say(client,'Find parking in Hyderabad tomorrow at 5 PM for two hours for a car with EV charging')
    assert first['status']=='AWAITING_SELECTION',first
    assert first['cards']
    parking_id=first['cards'][0]['id']
    availability=say(client,action='select_facility',value=parking_id)
    assert availability['status']=='SLOTS_AVAILABLE',availability
    assert availability['cards']
    assert {s['id'] for s in availability['cards']}=={'EV01'}
    assert all('₹' in s['detail'] for s in availability['cards'])


def test_conversation_pending_write_cannot_be_duplicated_or_implicitly_confirmed(client):
    vehicle(client)
    first=say(client,'Find parking in Hyderabad tomorrow at 4 PM for two hours for a car')
    assert first['cards']
    second=say(client,action='select_facility',value=first['cards'][0]['id'])
    assert second['cards']
    third=say(client,action='select_slot',value=second['cards'][0]['id'])
    assert third['status']=='AWAITING_CONFIRMATION'
    assert client.post('/api/assistant/chat',json={'action':'select_slot','value':second['cards'][0]['id']}).status_code==409
    not_consent=say(client,'Yes, please proceed')
    assert 'explicit confirmation' in not_consent['message']
    assert not_consent['status']=='AWAITING_CONFIRMATION'
    assert not client.get('/api/bookings').json()['reservations']
    discarded=say(client,action='discard_pending')
    assert discarded['status']=='SLOTS_AVAILABLE'
    assert client.post('/api/assistant/execute',json={'receipt':third['confirmation']['receipt']}).status_code==409


def test_unsupported_mandatory_feature_is_not_silently_dropped(client):
    first=say(client,'Find valet parking in Hyderabad tomorrow at 5 PM for two hours for a car')
    assert 'cannot guarantee' in first['message']
    assert not first['cards']
    assert not client.get('/api/bookings').json()['reservations']


def test_stale_tab_cannot_overwrite_newer_answer(client):
    first=say(client,'Find parking in Hyderabad tomorrow evening')
    shared={k:first[k] for k in ('conversation_id','revision')}
    next_turn=client.post('/api/assistant/chat',json={**shared,'text':'6 pm'})
    assert next_turn.status_code==200
    assert client.post('/api/assistant/chat',json={**shared,'text':'5 pm'}).status_code==409
    assert client.get('/api/assistant/chat').json()['messages']==next_turn.json()['messages']
