from test_conversational_assistant import say
from test_cross_module_e2e import client, vehicle


def test_list_then_spoken_name_and_collect_details(client):
    vehicle(client)
    listing=say(client,'can you list the parking facilities')
    cid=listing['conversation_id']
    assert listing['status']=='AWAITING_SELECTION'
    assert {c['id'] for c in listing['cards']} >= {'PARK-001','PARK-002'}
    selected=say(client,'Lakeview public Park',conversation_id=cid)
    # V21: naming a listed facility shows its spaces first (no interval needed).
    assert selected['status']=='INVENTORY' and selected['cards']
    time=say(client,'tomorrow at 4:00 p.m.',conversation_id=cid)
    assert 'long' in time['message']
    duration=say(client,'two hours',conversation_id=cid)
    assert 'vehicle' in duration['message']
    slots=say(client,'car',conversation_id=cid)
    assert slots['status']=='SLOTS_AVAILABLE'
    assert slots['cards'] and all(c['kind']=='slot' for c in slots['cards'])


def test_list_slots_without_facility_shows_directory(client):
    result=say(client,'can you list the parking slots available')
    assert result['status']=='AWAITING_SELECTION'
    assert result['cards'] and all(c['kind']=='facility' for c in result['cards'])


def test_greeted_city_directory_needs_no_arrival(client):
    result=say(client,'Hi Lara, list all parking facilities in Hyderabad')
    assert result['status']=='AWAITING_SELECTION'
    assert result['cards'] and all(c['kind']=='facility' for c in result['cards'])
    assert 'arrive' not in result['message'].lower()
