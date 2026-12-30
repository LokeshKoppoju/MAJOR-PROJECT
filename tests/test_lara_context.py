"""Regression cases for spoken result references and shared conversation state."""
import pytest

from application.spoken_selection import match_selection, ranked_matches
from test_cross_module_e2e import client


@pytest.fixture
def facilities():
    return [
        {'parking_id': 'PARK-001', 'name': 'Metro Parking', 'address': 'Hitech City, Hyderabad',
         'distance_meters': 100, 'price_estimate': {
             'currency': 'INR', 'freshness': 'FRESH', 'estimated_total_minor': 9000}},
        {'parking_id': 'PARK-003', 'name': 'Business Parking', 'address': 'Gachibowli, Hyderabad',
         'distance_meters': 300, 'price_estimate': {
             'currency': 'INR', 'freshness': 'FRESH', 'estimated_total_minor': 5000}},
    ]


@pytest.mark.parametrize(('utterance', 'expected'), [
    ('Gachibowli one', 'PARK-003'), ('The one near Hitech City.', 'PARK-001'),
    ('The cheaper one', 'PARK-003'), ('The closest one', 'PARK-001'),
    ('Which one is closest?', None), ('Hyderabad one', None),
])
def test_resolve_current_facilities(facilities, utterance, expected):
    actual = match_selection(utterance, 'AWAITING_SELECTION', facilities, [])
    assert actual == (('select_facility', expected) if expected else None)


def test_expired_price_and_distance_tie(facilities):
    facilities[1]['price_estimate']['freshness'] = 'STALE'
    assert ranked_matches(facilities, 'cheapest') == [facilities[0]]
    facilities[1]['distance_meters'] = 100
    assert match_selection('the closest one', 'AWAITING_SELECTION', facilities, []) is None


def test_spoken_basement_space():
    slots = [{'slot_code': 'G-EV01'}, {'slot_code': 'B1-EV01'}, {'slot_code': 'B2-EV01'}]
    assert match_selection('the first basement slot', 'SLOTS_AVAILABLE', [], slots) == ('select_slot', 'B1-EV01')
    assert match_selection('B1 EV zero one', 'SLOTS_AVAILABLE', [], slots) == ('select_slot', 'B1-EV01')


@pytest.mark.parametrize('utterance', ['Hi Lara', 'Hii Lara', 'Hey Lara', 'Good morning Lara'])
def test_gateway_greeting_leaves_trip_pending(client, utterance):
    first = client.post('/api/assistant/chat', json={'text': 'Find EV charging parking in Hyderabad tomorrow at 5 PM for two hours'})
    assert first.status_code == 200
    assert 'vehic' in first.json()['message'].lower() or 'driving' in first.json()['message'].lower()
    greeting = client.post('/api/assistant/chat', json={'text': utterance})
    assert greeting.status_code == 200
    assert 'lara' in greeting.json()['message'].lower()
    assert 'location' not in greeting.json()['message'].lower()
    response = client.post('/api/assistant/chat', json={'text': 'car'})
    assert response.status_code == 200
    assert response.json()['cards']


@pytest.mark.parametrize('include_vehicle', [True, False])
def test_combined_request_prepares_a_quoted_hold_without_committing(client, include_vehicle):
    from test_cross_module_e2e import vehicle

    vehicle(client)
    vehicle_phrase = ' for my Car' if include_vehicle else ''
    command = (f'Hey Lara, find me an available EV charging spot{vehicle_phrase} near Central Metro tomorrow at 3 PM. '
               'I’ll stay for two hours. Check which option is closest, tell me the estimated total, '
               'and prepare a hold for the best match.')
    state = client.post('/api/assistant/chat', json={'text': command}).raise_for_status().json()
    if not include_vehicle:
        assert not state['confirmation']
        assert 'vehicle' in state['message'].lower()
        state = client.post('/api/assistant/chat', json={
            'text': 'The Car', 'revision': state['revision'], 'conversation_id': state['conversation_id'],
        }).raise_for_status().json()
    review = state['confirmation']
    assert review and review['tool'] == 'create_hold'
    assert '₹' in state['message']
    assert 'km from your search location' in state['message']
    assert review['preview']['slot']['estimated_amount'] > 0
    assert client.get('/api/bookings').raise_for_status().json()['reservations'] == []
    assert 'hour' not in state['message'].lower() or 'would you like' in state['message'].lower()


def test_no_hold_when_explicitly_declined():
    from application.lara import _explicit_search_goal
    assert _explicit_search_goal('Find the closest option, but do not prepare a hold.') == 'closest'


def test_original_hitech_request_captures_explicit_facts(monkeypatch):
    from application import conversation_manager as chat
    monkeypatch.setenv('PARKFLOW_HYDERABAD_DEMO', 'true')
    state = chat.new_state()
    chat.explicit_updates(
        'Hey Lara, find me an available EV charging spot for my Car near Hitech City tomorrow at 3 PM. '
        'I’ll stay for two hours. Check which option is closest, tell me the estimated total, '
        'and prepare a hold for the best match.', state
    )
    assert state.slots.vehicle_type == 'CAR'
    assert state.slots.origin == 'Hitech City'
    assert state.slots.duration_minutes == 120
    assert state.slots.required_features == ['EV_CHARGING']
    assert 'T15:00:' in state.slots.start_time
    assert chat.missing_question(state) is None
