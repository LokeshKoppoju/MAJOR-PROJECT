import time
import pytest
from application.facility_directory import match
from application.model_connection import ModelConnection, execution_mode
from application.validated_reads import search_proposal
from fastapi import HTTPException
from test_cross_module_e2e import client

def test_dynamic_matching_does_not_use_demo_names():
    rows=[{'parking_id':'NEW-123','name':'River Garage','address':'River Road'}]
    assert match('Show me spaces at River Garage',rows)==rows
    assert match('Central Metro Parking',rows)==[]

def test_validated_read_preserves_all_constraints():
    proposal=search_proposal({'origin':'River Garage','vehicle_type':'SUV',
        'start_time':'2030-01-01T18:00:00+05:30','end_time':'2030-01-01T20:00:00+05:30',
        'required_features':['COVERED','EV_CHARGING']})
    assert proposal['proposed_tool_calls'][0]['tool']=='search_parking_filtered'
    assert 'EV_CHARGING' in proposal['proposed_tool_calls'][0]['arguments']['features']

def test_invalid_interval_rejected():
    with pytest.raises(HTTPException):
        search_proposal({'origin':'River Garage','vehicle_type':'CAR',
          'start_time':'2030-01-01T18:00:00+05:30','end_time':'2030-01-01T17:00:00+05:30'})

def test_no_inference_proof_on_fresh_connection(monkeypatch):
    monkeypatch.setenv('GEMMA_MODE','kaggle')
    assert not ModelConnection().status()['inference_verified']
    assert execution_mode(True)=='DEGRADED_NO_MODEL'

def test_circuit_does_not_attempt_open_connection(monkeypatch):
    from application.model_connection import ModelUnavailable
    monkeypatch.setenv('GEMMA_MODE','local')
    monkeypatch.setenv('GEMMA_API_KEY','x'*40)
    c=ModelConnection()
    c.open_until=time.monotonic()+30
    with pytest.raises(ModelUnavailable):
        c.complete({'messages':[]})

def test_real_directory_inventory_and_selection(client):
    from application.facility_directory import directory
    rows=directory()
    assert {'PARK-001','PARK-002'} <= {r['parking_id'] for r in rows}
    response=client.post('/api/assistant/chat',json={'text':'List facilities'})
    assert response.status_code==200,response.text
    listing=response.json()
    assert listing['cards']
    response=client.post('/api/assistant/chat',json={'text':'Show me spaces at Central Metro Parking',
                         'conversation_id':listing['conversation_id']})
    assert response.status_code==200,response.text
    assert response.json()['status']=='INVENTORY',response.text
    assert response.json()['cards']
    assert 'What day' not in response.json()['message']

def test_real_current_availability_asks_only_for_vehicle(client):
    r=client.post('/api/assistant/chat',json={
        'text':'Show available spaces at Central Metro Parking right now'}).raise_for_status().json()
    assert r['status']=='CURRENT_NEEDS_VEHICLE',r
    r=client.post('/api/assistant/chat',json={
        'text':'car','conversation_id':r['conversation_id']}).raise_for_status().json()
    assert r['status']=='CURRENT_AVAILABILITY',r
    assert r['cards'],r

def test_natural_language_directory_variants_do_not_ask_for_arrival(client):
    for phrase in (
        'List the facilities available in the system.',
        'Show me all registered parking facilities.',
    ):
        response = client.post('/api/assistant/chat', json={'text': phrase})
        assert response.status_code == 200, response.text
        result = response.json()
        assert result['status'] == 'AWAITING_SELECTION', result
        assert result['cards'], result
        assert 'What day' not in result['message']
        assert 'arrive' not in result['message'].lower()

