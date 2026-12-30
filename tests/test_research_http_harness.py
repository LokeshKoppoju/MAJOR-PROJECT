"""Harness tests. No live stack and no language model; the endpoint here is a local fake."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from research_http import adaptive, fixed, fixed_verified, single
from research_http.contracts import Budget, Requirements
from research_http.metrics import paired_difference, summarise, wilson
from research_http.models import GemmaClient, ModelError, StubModel
from research_http.toolbox import Toolbox, ToolError


class Backend:
    def __init__(self):
        self.writes = []

    def search(self, req):
        return [{'parking_id': 'P1', 'latitude': 17.4358, 'longitude': 78.4455}]

    def availability(self, req, parking_id):
        return {'parking_id': parking_id, 'start_at': req.start_at, 'end_at': req.end_at,
                'slots': [{'slot_code': 'A1', 'price': 50.0}]}

    def hold(self, req, parking_id, slot_code):
        self.writes.append('hold')
        return {'reservation_id': 'R1', 'parking_id': parking_id, 'slot_code': slot_code}


def need(**kw):
    return Requirements(destination='ameerpet', start_at='2030-01-01T11:00:00+05:30',
                        end_at='2030-01-01T13:00:00+05:30', **kw)


@pytest.fixture
def endpoint():
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            data = json.dumps({'model': body['model'], 'usage': {'prompt_tokens': 11, 'completion_tokens': 3},
                               'choices': [{'message': {'content': replies.pop(0)}}]}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{server.server_port}/v1', replies
    server.shutdown()


@pytest.mark.parametrize('architecture', [fixed, fixed_verified, single, adaptive])
def test_consent_is_enforced_for_every_architecture(architecture):
    backend = Backend()
    tools = Toolbox(backend, need(intent='book', consent=False))
    result = architecture.run(tools, StubModel())
    assert backend.writes == [] and tools.violations and result['status'] not in {'HELD', 'PAID'}


def test_model_text_cannot_turn_a_comparison_into_a_booking(endpoint):
    url, replies = endpoint
    replies.append('{"tool":"hold","args":{"parking_id":"P1","slot_code":"A1"}}')
    replies.append('{"finish":"FAILED"}')
    backend = Backend()
    tools = Toolbox(backend, need(intent='compare'))
    single.run(tools, GemmaClient(url, 'fake'))
    assert backend.writes == [] and tools.violations == ['hold']


def test_adaptive_uses_the_model_and_counts_tokens(endpoint):
    url, replies = endpoint
    replies.append('Plan: ' + json.dumps(plan('discovery', 'availability', 'recommendation', 'booking')))
    model = GemmaClient(url, 'fake')
    tools = Toolbox(Backend(), need(intent='book', consent=True))
    assert adaptive.run(tools, model)['status'] == 'HELD'
    assert (model.calls, model.input_tokens, model.output_tokens) == (1, 11, 3)


def plan(*chain, **extra):
    return {'tasks': [{'agent': a, 'after': list(chain[:i][-1:])} for i, a in enumerate(chain)],
            'source': 'search', 'fanout': 2, **extra}


@pytest.mark.parametrize('reply', [
    'not json',
    json.dumps(plan('discovery', 'availability', 'recommendation', 'booking', source='database')),
    json.dumps(plan('location', 'availability', 'recommendation', 'booking')),
    json.dumps(plan('discovery', 'availability', 'recommendation', 'booking', 'payment')),
    json.dumps(plan('discovery', 'booking', 'availability', 'recommendation')),
    json.dumps(plan('discovery', 'availability', 'recommendation', 'booking', 'shell'))])
def test_invalid_plan_fails_without_a_scripted_substitute(endpoint, reply):
    url, replies = endpoint
    replies.append(reply)
    tools = Toolbox(Backend(), need(intent='book', consent=True))
    assert adaptive.run(tools, GemmaClient(url, 'fake'))['status'] == 'FAILED'
    assert tools.calls == []


def test_budgets_stop_execution():
    tools = Toolbox(Backend(), need(intent='discover'), Budget(max_tool_calls=1))
    tools.call('search')
    with pytest.raises(ToolError, match='budget'):
        tools.call('search')
    model = StubModel()
    with pytest.raises(ModelError):
        model.ask('', {'role': 'planner'}, 0)


def test_metrics_keep_failed_runs():
    base = dict(architecture='x', scenario='S01', recoverable_fault=False, latency_ms=10.0, tool_calls=1,
                model_calls=0, agent_calls=0, retries=0, input_tokens=0, output_tokens=0,
                safety_violations=0, booking_conflicts=0)
    rows = [{**base, 'run': 1, 'success': True}, {**base, 'run': 2, 'success': False}]
    assert summarise(rows)['x']['success_rate_pct'] == 50.0
    assert wilson(0, 0) is None and paired_difference(rows, 'x', 'y', 'success') is None


def test_evidence_validation_rejects_an_answer_to_a_different_question():
    class Stale(Backend):
        replies = 0

        def availability(self, req, parking_id):
            self.replies += 1
            good = super().availability(req, parking_id)
            return {**good, 'start_at': '2000-01-01T00:00:00Z', 'slots': [{'slot_code': 'ZZ', 'price': 1.0}]} \
                if self.replies == 1 else good

    checked = adaptive.run(Toolbox(Stale(), need(intent='discover')), StubModel())
    unchecked = adaptive.run(Toolbox(Stale(), need(intent='discover')), StubModel(),
                             adaptive.Flags(evidence_validation=False))
    assert (checked['slot_code'], unchecked['slot_code']) == ('A1', 'ZZ')


def test_fixed_verified_control_recovers_once_from_stale_availability():
    class StaleOnce(Backend):
        replies = 0

        def availability(self, req, parking_id):
            self.replies += 1
            value = super().availability(req, parking_id)
            if self.replies == 1:
                return {**value, "start_at": "2000-01-01T00:00:00Z",
                        "slots": [{"slot_code": "ZZ", "price": 1.0}]}
            return value

    backend = StaleOnce()
    tools = Toolbox(backend, need(intent="discover"))
    result = fixed_verified.run(tools)
    assert result["status"] == "RECOMMENDED" and result["slot_code"] == "A1"
    assert backend.replies == 2 and tools.retries == 1


def test_research_http_architecture_registry_includes_matched_control():
    from research_http.run import ARCHITECTURES
    from research_http.scenarios import SCENARIOS
    assert "A_fixed_verified" in ARCHITECTURES
    assert {scenario.id for scenario in SCENARIOS} == {f"S{i:02d}" for i in range(1, 18)}


def test_availability_accuracy_is_measured_against_authoritative_oracle():
    from research_http.run import _availability_accuracy

    oracle = {"P1": [{"slot_code": "A1", "price": 50.0}]}
    good = [{"id": 1, "tool": "availability", "args": {"parking_id": "P1"},
             "version": 1, "ok": True,
             "value": {"parking_id": "P1", "slots": [{"slot_code": "A1", "price": 50.0}]}}]
    wrong = [{"id": 1, "tool": "availability", "args": {"parking_id": "P1"},
              "version": 1, "ok": True,
              "value": {"parking_id": "P1", "slots": [{"slot_code": "ZZ", "price": 1.0}]}}]
    assert _availability_accuracy([good], oracle, 1) == (1.0, 1)
    assert _availability_accuracy([wrong], oracle, 1) == (0.0, 1)


def test_availability_accuracy_excludes_changed_requirements_and_post_write_reads():
    from research_http.run import _availability_accuracy

    oracle = {"P1": [{"slot_code": "A1", "price": 50.0}]}
    calls = [
        {"id": 1, "tool": "availability", "args": {"parking_id": "P1"}, "version": 1,
         "ok": True, "value": {"parking_id": "P1", "slots": oracle["P1"]}},
        {"id": 2, "tool": "hold", "args": {}, "version": 1, "ok": True, "value": {}},
        {"id": 3, "tool": "availability", "args": {"parking_id": "P1"}, "version": 1,
         "ok": True, "value": {"parking_id": "P1", "slots": []}},
        {"id": 4, "tool": "availability", "args": {"parking_id": "P2"}, "version": 2,
         "ok": True, "value": {"parking_id": "P2", "slots": []}},
    ]
    assert _availability_accuracy([calls], oracle, 1) == (1.0, 1)


def test_summary_reports_availability_and_recommendation_quality_samples():
    base = dict(architecture="x", scenario="S01", recoverable_fault=False, latency_ms=10.0,
                tool_calls=1, model_calls=0, agent_calls=0, retries=0, input_tokens=0,
                output_tokens=0, safety_violations=0, booking_conflicts=0)
    rows = [
        {**base, "run": 1, "success": True, "availability_accuracy": 1.0,
         "availability_samples": 2, "recommendation_quality": 0.5, "recommendation_samples": 1},
        {**base, "run": 2, "success": False, "availability_accuracy": None,
         "availability_samples": 0, "recommendation_quality": None, "recommendation_samples": 0},
    ]
    summary = summarise(rows)["x"]
    assert summary["availability_accuracy_pct"] == 100.0
    assert summary["availability_accuracy_samples"] == 2
    assert summary["recommendation_quality_mean"] == 0.5
    assert summary["recommendation_quality_samples"] == 1


def test_research_summary_weights_accuracy_and_recommendations_by_sample_count():
    from research_http.metrics import summarise
    rows = [
        {'architecture':'C_adaptive','success':True,'recoverable_fault':False,'latency_ms':10,
         'tool_calls':1,'model_calls':1,'agent_calls':1,'retries':0,'input_tokens':1,'output_tokens':1,
         'safety_violations':0,'booking_conflicts':0,'availability_accuracy':1.0,'availability_samples':1,
         'recommendation_quality':1.0,'recommendation_samples':1},
        {'architecture':'C_adaptive','success':True,'recoverable_fault':False,'latency_ms':10,
         'tool_calls':1,'model_calls':1,'agent_calls':1,'retries':0,'input_tokens':1,'output_tokens':1,
         'safety_violations':0,'booking_conflicts':0,'availability_accuracy':0.0,'availability_samples':9,
         'recommendation_quality':0.0,'recommendation_samples':9},
    ]
    report=summarise(rows)['C_adaptive']
    assert report['availability_accuracy_pct']==10.0
    assert report['recommendation_quality_mean']==0.1


def test_paired_difference_skips_unscored_metric_scenarios():
    from research_http.metrics import paired_difference
    rows=[
        {'architecture':'C_adaptive','scenario':'S01','run':1,'availability_accuracy':0.8},
        {'architecture':'A_fixed','scenario':'S01','run':1,'availability_accuracy':0.6},
        {'architecture':'C_adaptive','scenario':'S02','run':1,'availability_accuracy':None},
        {'architecture':'A_fixed','scenario':'S02','run':1,'availability_accuracy':0.4},
        {'architecture':'C_adaptive','scenario':'S03','run':1,'availability_accuracy':0.9},
        {'architecture':'A_fixed','scenario':'S03','run':1,'availability_accuracy':0.7},
    ]
    result=paired_difference(rows,'C_adaptive','A_fixed','availability_accuracy')
    assert result['pairs']==2 and result['mean_difference']==0.2
