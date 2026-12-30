"""V26 regressions: complex input, deadlines, queueing and circuit behaviour.

Every model here is a local HTTP fixture. Nothing in this file is Gemma evidence.
"""
import datetime as dt
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from application import conversation_manager as chat
from application import lara
from application.agent_platform import scheduler
from application.agent_platform.store import Store
from application.model_config import lara_planning_timeout, ModelTimeoutConfigError
from application.model_connection import ModelConnection, ModelUnavailable, connection

NOW = dt.datetime(2026, 12, 30, 8, 0, tzinfo=chat.TZ)
BASE = 'Find parking near Gachibowli tomorrow from 9 AM to 11 AM for an SUV'
MODEL = 'gemma-4-e4b-it'

@pytest.mark.parametrize('text', [
    'List facilities',
    'List the facilities available in the system.',
    'Show me all registered parking facilities',
    'Can you list all facilities in Hyderabad?',
    'Hi Lara, please show me the facilities available in the system.',
])
def test_directory_requests_are_recognized_without_trip_details(text):
    from application.facility_directory import is_directory_request
    assert is_directory_request(text)


@pytest.mark.parametrize('text', [
    'Find parking near Cyber Towers tomorrow',
    'Show available parking spaces right now',
    'List facilities near Cyber Towers for tomorrow at 10 AM',
])
def test_facility_directory_classifier_does_not_capture_parking_searches(text):
    from application.facility_directory import is_directory_request
    assert not is_directory_request(text)


def test_directory_request_bypasses_live_planner_even_with_stale_search_intent(monkeypatch):
    state = chat.new_state()
    state.intent = 'search_parking'
    state.status = 'COLLECTING_INFORMATION'
    calls = []

    def process(*args, **kwargs):
        calls.append((args, kwargs))
        return {'status': 'AWAITING_SELECTION', 'message': 'Registered facilities', 'cards': []}

    monkeypatch.setattr(lara, '_process', process)
    monkeypatch.setattr(lara, 'plan_turn', lambda *a, **k: pytest.fail('directory listing must not invoke Gemma planner'))
    result = lara._conversational_turn(
        SimpleNamespace(dbconn=None), {'id': 'u'}, 'k', state,
        'List the facilities available in the system.'
    )
    assert calls and result['status'] == 'AWAITING_SELECTION'

def test_conversation_manager_lists_facilities_for_natural_phrase_without_arrival(monkeypatch):
    state = chat.new_state()
    state.intent = 'search_parking'  # simulate the stale intent that exposed the bug
    state.status = 'COLLECTING_INFORMATION'
    directory = [
        {'parking_id': 'PARK-001', 'name': 'Lakeview Public Park'},
        {'parking_id': 'PARK-002', 'name': 'Central Metro Parking'},
    ]
    monkeypatch.setattr(chat, 'load', lambda *a: state)
    monkeypatch.setattr(chat, 'save', lambda *a: None)
    monkeypatch.setattr(chat.services, 'MODE', 'deterministic_test')
    calls = []

    def read_directory(dbconn, user, current, tool, args, prepare):
        calls.append(tool)
        assert tool == 'list_facilities'
        return {'result': {'facilities': directory}}

    monkeypatch.setattr(chat, 'traced_prepare', read_directory)
    result = chat.process(
        None, {'id': 'u'}, 'session',
        'List the facilities available in the system.', 'message', None,
        lambda *a, **k: None, lambda *a, **k: None,
    )
    assert calls == ['list_facilities']
    assert result['status'] == 'AWAITING_SELECTION'
    assert {card['id'] for card in result['cards']} == {'PARK-001', 'PARK-002'}
    assert 'arrive' not in result['message'].lower()


def parse(*texts):
    state = chat.new_state()
    for text in texts:
        chat.explicit_updates(text, state, NOW)
    return state


def facts(state):
    s = state.slots
    return (s.origin, s.start_time and s.start_time[11:16], s.duration_minutes, s.vehicle_type)


# ---------- complex input (server parser, no model) ----------

def test_long_multi_constraint_request_keeps_every_condition():
    s = parse('Find covered parking near Gachibowli tomorrow from 9 AM to 11 AM, preferably under '
              '100 rupees, for an SUV, with EV charging.').slots
    assert (s.origin, s.vehicle_type, s.duration_minutes) == ('Gachibowli', 'SUV', 120)
    assert s.required_features == ['COVERED', 'EV_CHARGING']
    assert s.preferred_price_max_minor == 10000 and s.max_budget_minor is None


def test_cyber_towers_request_keeps_landmark_separate_from_time_range():
    s = parse("I'm going to HITEC City tomorrow by car. Find parking near Cyber Towers "
              "from 10 AM to 12 PM and recommend an available spot.").slots
    assert s.origin == 'Cyber Towers'
    assert s.start_time.endswith('T10:00:00+05:30')
    assert s.end_time.endswith('T12:00:00+05:30')
    assert s.duration_minutes == 120


@pytest.mark.parametrize('text,expected', [
    ('Make it 30 minutes later.', ('Gachibowli', '09:30', 120, 'SUV')),
    ('Make it half an hour earlier.', ('Gachibowli', '08:30', 120, 'SUV')),
    ('Extend the duration by 30 minutes.', ('Gachibowli', '09:00', 150, 'SUV')),
    ('I initially asked for 9 AM, but change it to 10:30 AM and extend the duration by 30 minutes.',
     ('Gachibowli', '10:30', 150, 'SUV')),
    ('Change the start time to 10:30 AM. Keep my vehicle and location unchanged.',
     ('Gachibowli', '10:30', 120, 'SUV')),
    ('10 AM instead of 9 AM', ('Gachibowli', '10:00', 120, 'SUV')),
    ('Show options similar in price', ('Gachibowli', '09:00', 120, 'SUV')),
    ('Keep it within my budget', ('Gachibowli', '09:00', 120, 'SUV')),
])
def test_corrections_change_only_what_was_corrected(text, expected):
    assert facts(parse(BASE, text)) == expected


def test_extension_without_a_known_duration_is_never_treated_as_the_duration():
    state = parse('Find parking near Gachibowli tomorrow at 9 AM for a car', 'extend it by 30 minutes')
    assert state.slots.duration_minutes is None
    assert 'How long' in chat.missing_question(state)


def test_range_with_one_meridiem_starts_at_the_first_time():
    assert facts(parse('Find parking near Gachibowli tomorrow from 9 to 11 AM for a car'))[1:3] == ('09:00', 120)


@pytest.mark.parametrize('text,vehicle', [
    ('exclude facilities that do not support SUVs', 'SUV'),
    ('not a car, an SUV', 'SUV'),
    ('I need a car park for my motorcycle', 'MOTORCYCLE'),
])
def test_vehicle_extraction(text, vehicle):
    assert parse(text).slots.vehicle_type == vehicle


def test_prioritised_security_is_a_preference_and_is_disclosed():
    state = parse('Find something within 3 km, but prioritise security over price.')
    assert state.slots.preferred_features == ['SECURITY'] and not state.slots.required_features
    assert state.slots.max_distance_meters == 3000
    assert 'security' in chat.unverifiable_conditions('prioritise security over price')[0]


def test_price_difference_is_not_a_budget_and_conditional_ranking_is_disclosed():
    text = 'Find the cheapest first, but show the closest if the price difference is less than 20 rupees.'
    s = parse(text).slots
    assert s.price_preference == 'cheapest' and s.max_budget_minor is None
    assert chat.unverifiable_conditions(text)


def test_ambiguous_and_conflicting_input_asks():
    assert 'today' in chat.missing_question(
        parse('Find parking near Gachibowli today or tomorrow at 9 PM')).lower()
    conflict = parse('Find parking near Gachibowli tomorrow from 9 AM to 11 AM for 3 hours for a car')
    assert conflict.pending_question == 'CONFLICTING_DURATION'


def test_feature_questions_resolve_only_against_current_cards():
    rows = [{'parking_id': str(i)} for i in range(3)]
    assert lara.feature_question_targets('Does the second facility have EV charging?', rows) == [1]
    assert lara.feature_question_targets(
        'Compare the first three facilities and tell me which has covered parking', rows) == [0, 1, 2]
    assert lara.feature_question_targets('Does the third one have EV charging?', rows[:2]) == []
    assert lara.feature_question_targets('Book the second covered option', rows) == []


def test_planner_context_is_compact_and_keeps_constraints():
    state = parse('Find covered parking near Gachibowli tomorrow at 9 AM for 2 hours for a car under ₹90')
    state.facilities = [{'parking_id': 'PARK-001', 'name': 'One', 'address': 'x' * 100, 'distance_meters': 10.4,
                         'supported_features': ['COVERED']}]
    state.selected_facility = 'PARK-001'
    data = lara.planner_context(state, 'the second one')
    assert data['trip']['max_budget_minor'] == 9000 and data['selected'] == 1
    assert 'address' not in json.dumps(data) and data['utterance'] == 'the second one'


def test_usual_place_never_invents_a_facility(monkeypatch):
    state = chat.new_state()
    monkeypatch.setattr(chat, 'save', lambda *a: None)
    monkeypatch.setattr(lara, 'plan_turn', lambda *a: pytest.fail('no model needed'))
    result = lara.conversational_turn(SimpleNamespace(dbconn=None), {'id': 'u'}, 'k', state,
                                      'Book the usual place tomorrow, same time.')
    assert 'name' in result['message'] and not result['confirmation']


@pytest.mark.parametrize('amount,prepared', [(150, False), (None, False), (80, True)])
def test_hold_preview_respects_hard_budget(monkeypatch, amount, prepared):
    state = parse('Find parking near Gachibowli tomorrow at 9 AM for 2 hours for a car under ₹100')
    state.facilities = [{'parking_id': 'PARK-001'}]
    state.selected_facility = 'PARK-001'
    state.status = 'SLOTS_AVAILABLE'
    state.available_slots = [{'slot_code': 'A01', 'estimated_amount': amount}]
    monkeypatch.setattr(chat, 'load', lambda *a: state)
    monkeypatch.setattr(chat, 'save', lambda *a: None)
    calls = []

    def pms(*a, **k):
        calls.append(a)
        raise RuntimeError('reached booking preparation')
    if prepared:
        with pytest.raises(RuntimeError):
            chat.process(None, {'id': 'u'}, 'k', '', 'select_slot', 'A01', pms, pms)
    else:
        reply = chat.process(None, {'id': 'u'}, 'k', '', 'select_slot', 'A01', pms, pms)
        assert 'did not prepare' in reply['message'] and not calls


# ---------- transport, deadlines, circuit ----------

@pytest.fixture
def model(monkeypatch):
    control = {'delay': 0, 'gap': 0, 'status': 200, 'raw': None, 'model': MODEL,
               'content': '{"action":"continue"}', 'finish': 'stop', 'requests': []}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            control['requests'].append(json.loads(self.rfile.read(int(self.headers['Content-Length']))))
            time.sleep(control['delay'])
            body = control['raw'] if control['raw'] is not None else json.dumps({
                'model': control['model'], 'usage': {'prompt_tokens': 7, 'completion_tokens': 3},
                'choices': [{'finish_reason': control['finish'],
                             'message': {'content': control['content']}}]}).encode()
            try:
                self.send_response(control['status'])
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body[:5])
                self.wfile.flush()
                time.sleep(control['gap'])
                self.wfile.write(body[5:])
            except OSError:
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    server.daemon_threads = True
    server.block_on_close = False
    threading.Thread(target=server.serve_forever, daemon=True).start()
    for key, value in {'GEMMA_MODE': 'local', 'GEMMA_API_KEY': 'k' * 40, 'GEMMA_MODEL': MODEL,
                       'GEMMA_BASE_URL': f'http://127.0.0.1:{server.server_port}/v1',
                       'GEMMA_TIMEOUT_SECONDS': '30', 'AGENT_PLATFORM_ENABLED': 'false'}.items():
        monkeypatch.setenv(key, value)
    for name, value in {'failures': 0, 'open_until': 0, 'probing': False, 'last_success': None}.items():
        monkeypatch.setattr(connection, name, value)
    yield control
    server.shutdown()
    server.server_close()


BODY = {'messages': [{'role': 'user', 'content': 'hi'}], 'max_tokens': 20}


def failure(client, timeout=5, **kwargs):
    with pytest.raises(ModelUnavailable) as caught:
        client.complete(dict(BODY), timeout=timeout, **kwargs)
    return caught.value.code


def test_deadline_is_total_not_per_socket_read(model):
    model.update(delay=.7, gap=.7)  # each phase alone is inside the 1 s budget
    started = time.monotonic()
    assert failure(ModelConnection(), timeout=1) == 'MODEL_READ_TIMEOUT'
    assert time.monotonic() - started < 1.35


@pytest.mark.parametrize('change,code', [
    ({'raw': b'not json'}, 'MODEL_INVALID_JSON'),
    ({'model': 'other'}, 'MODEL_WRONG_IDENTITY'),
    ({'status': 401}, 'MODEL_AUTH_ERROR'),
    ({'status': 503}, 'MODEL_HTTP_ERROR'),
    ({'raw': b'x' * 70000}, 'MODEL_RESPONSE_TOO_LARGE'),
])
def test_failures_are_categorised_and_never_mark_ready(model, change, code):
    model.update(change)
    client = ModelConnection()
    assert failure(client) == code
    status = client.status()
    assert not status['inference_verified'] and status['circuit'] == 'open'
    assert failure(client) == 'MODEL_CIRCUIT_OPEN'
    assert len(model['requests']) == 1  # no retry of a non-connect error


def test_bad_request_and_short_budget_do_not_open_the_circuit(model):
    client = ModelConnection()
    model['status'] = 400
    assert failure(client) == 'MODEL_HTTP_ERROR'
    model.update(status=200, delay=.6)
    assert failure(client, timeout=.3) == 'MODEL_READ_TIMEOUT'
    assert client.status()['circuit'] == 'closed'


def test_circuit_recovers_after_a_valid_completion(model):
    client = ModelConnection()
    model['status'] = 503
    failure(client)
    client.open_until = 0
    model['status'] = 200
    client.complete(dict(BODY), timeout=5)
    assert client.status()['inference_verified'] and client.failures == 0
    assert client.recent[-1]['prompt_tokens'] == 7


def test_connection_refused_retries_once_within_the_deadline(model, monkeypatch):
    monkeypatch.setenv('GEMMA_BASE_URL', 'http://127.0.0.1:1/v1')
    client = ModelConnection()
    assert failure(client, timeout=5) == 'MODEL_CONNECT_TIMEOUT'
    assert client.recent[-1]['retries'] == 1 and client.recent[-1]['total_ms'] < 5000


def test_cancellation_during_inference_is_prompt_and_neutral(model):
    model['delay'] = 3
    cancelled = threading.Event()
    threading.Timer(.3, cancelled.set).start()
    client = ModelConnection()
    started = time.monotonic()
    assert failure(client, cancelled=cancelled) == 'REQUEST_CANCELLED'
    assert time.monotonic() - started < 1 and client.failures == 0


def test_health_probe_does_not_compete_with_a_real_request(model):
    model['delay'] = .8
    client = ModelConnection()
    worker = threading.Thread(target=lambda: client.complete(dict(BODY), timeout=5))
    worker.start()
    time.sleep(.2)
    client.probe()
    worker.join()
    assert len(model['requests']) == 1 and client.status()['circuit'] == 'closed'


def test_planner_is_no_longer_capped_at_twelve_seconds(model, monkeypatch):
    model['delay'] = 12.5
    monkeypatch.setenv('LARA_PLANNING_TIMEOUT_SECONDS', '20')
    assert lara.plan_turn(chat.new_state(), 'what about another').action == 'continue'


@pytest.mark.parametrize('change,code', [
    ({'content': '{"action":"confirm_booking"}'}, 'MODEL_SCHEMA_VALIDATION_FAILED'),
    ({'content': 'Sure! {"action":"continue"}'}, 'MODEL_SCHEMA_VALIDATION_FAILED'),
    ({'finish': 'length'}, 'MODEL_OUTPUT_TRUNCATED'),
])
def test_planner_rejects_invalid_output(model, change, code):
    model.update(change)
    with pytest.raises(ModelUnavailable) as caught:
        lara.plan_turn(chat.new_state(), 'hmm')
    assert caught.value.code == code
    request = model['requests'][-1]
    assert request['chat_template_kwargs'] == {'enable_thinking': False}
    assert request['response_format']['type'] == 'json_schema'


@pytest.mark.parametrize('value', ['4', '121', 'abc'])
def test_planning_timeout_bounds(value):
    with pytest.raises(ModelTimeoutConfigError):
        lara_planning_timeout({'LARA_PLANNING_TIMEOUT_SECONDS': value})
    assert lara_planning_timeout({}) == 45


# ---------- queue ----------

def test_local_queue_timeout_is_distinct():
    with scheduler.slot(None, 'planner', time.time() + 5):
        with pytest.raises(scheduler.QueueTimeout):
            with scheduler.slot(None, 'planner', time.time() + .3):
                pytest.fail('second request admitted')


def test_dead_waiter_does_not_block_the_shared_queue(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_DATABASE_URL', 'sqlite:///' + (tmp_path / 'q.sqlite').as_posix())
    monkeypatch.delenv('AGENT_REDIS_URL', raising=False)
    store = Store()
    store.migrate()
    with store.engine.begin() as c:
        c.execute(scheduler.tickets.insert().values(
            id='dead', role='planner', priority=0, created=time.time() - 60,
            expires=time.time() + 120, started=time.time() - 60, state='WAITING'))
    with scheduler.slot(store, 'planner', time.time() + 3) as usage:
        assert usage['queue_ms'] < 2000
    store.engine.dispose()


def test_oversized_stream_closes_async_generators_without_aclose_warning(model):
    import gc
    import warnings

    model['raw'] = b'x' * 70000
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always', RuntimeWarning)
        assert failure(ModelConnection()) == 'MODEL_RESPONSE_TOO_LARGE'
        gc.collect()
    leaked = [str(item.message) for item in caught
              if 'aclose' in str(item.message) or 'was never awaited' in str(item.message)]
    assert not leaked, leaked


def test_live_evaluator_separates_gemma_action_from_deterministic_parser_score():
    from scripts.evaluate_lara_live import score_planner_observation

    score = score_planner_observation(
        'search', {'search'}, {'vehicle_type': 'SUV', 'duration_minutes': 120},
        {'vehicle_type': 'SUV', 'duration_minutes': 120})
    assert score['planner_action_pass'] is True
    assert score['deterministic_parser_fact_pass'] is True
    assert 'not Gemma' in score['fact_source']

    wrong = score_planner_observation(
        'continue', {'search'}, {'vehicle_type': 'CAR'}, {'vehicle_type': 'SUV'})
    assert wrong['planner_action_pass'] is False
    assert wrong['deterministic_parser_fact_pass'] is False
    assert wrong['wrong_deterministic_facts'] == {'vehicle_type': 'CAR'}


def test_gateway_evaluator_starts_scenario_four_fresh_and_carries_five_six():
    from scripts.evaluate_lara_live import gateway_scenario_starts_new_session

    assert gateway_scenario_starts_new_session('4 correction', True) is True
    assert gateway_scenario_starts_new_session('5 follow-up', True) is False
    assert gateway_scenario_starts_new_session('6 booking safety', True) is False
    assert gateway_scenario_starts_new_session('7 long request', True) is True
    assert gateway_scenario_starts_new_session('5 follow-up', False) is True


def test_worker_handoff_is_a_typed_clarification_not_a_value_error(monkeypatch):
    from application.agent_platform.worker import HandoffRequired, wait

    class StoreResult:
        def one(self, table, key):
            return {'state': 'SUCCEEDED', 'result': json.dumps({'status': 'HANDOFF_REQUIRED'})}

    with pytest.raises(HandoffRequired):
        wait(StoreResult(), object(), 'task-id', {'deadline': time.time() + 1})


def test_gateway_task_journal_preserves_http_status_and_safe_detail():
    from fastapi import HTTPException
    from application.agent_platform.gateway import _error_label

    assert _error_label(HTTPException(503, 'Address lookup is not configured')) == (
        'HTTP_503:Address lookup is not configured'
    )
