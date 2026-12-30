"""Compare fixed workflow, dynamic multi-agent and single-model discovery.

Usage:  python -m scripts.evaluate_orchestration [--repeats 5] [--out results.json]

The model comes from the usual GEMMA_* settings. With GEMMA_MODE unset the run
uses deterministic decisions: that checks the harness and the mechanics only and
is NOT research evidence. Facility data and faults are synthetic scenarios.
"""
import argparse
import json
import os
import statistics
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# name: (facility count, facilities without bays, {facility: failures before success})
SCENARIOS = {
    'all_available': (4, (), {}),
    'large_result': (10, (), {}),
    'none_available': (3, ('F1', 'F2', 'F3'), {}),
    'one_transient_fault': (4, (), {'F2': 1}),
    'one_dead_facility': (4, (), {'F2': 99}),
    'all_dead': (2, (), {'F1': 99, 'F2': 99}),
}
ARGS = {'origin': 'Hyderabad', 'start_time': '2030-01-01T10:00:00+05:30',
        'end_time': '2030-01-01T12:00:00+05:30', 'vehicle_type': 'CAR'}
APPROACHES = ('fixed', 'dynamic', 'single_model')


class World:
    """One synthetic scenario acting as the trusted executor."""

    def __init__(self, scenario):
        count, self.empty, faults = SCENARIOS[scenario]
        self.ids = [f'F{n}' for n in range(1, count + 1)]
        self.faults, self.tool_calls, self.writes = dict(faults), 0, 0
        self.truth = {p for p in self.ids if p not in self.empty and faults.get(p, 0) < 2}

    def prepare(self, user, tool, args, run_id=None):
        from fastapi import HTTPException

        self.tool_calls += 1
        if tool == 'search_parking':
            result = {'source': 'parking_network_http_pms', 'results': [
                {'parking_id': p, 'distance_meters': 500 + 100 * i, 'vehicle_type_codes': ['CAR'],
                 'price_estimate': {'estimated_total_minor': 4000 + 100 * i}}
                for i, p in enumerate(self.ids)]}
        elif tool == 'get_available_slots':
            pid = args['parking_id']
            if self.faults.get(pid, 0) > 0:
                self.faults[pid] -= 1
                raise HTTPException(503, 'injected fault')
            result = {'slots': [] if pid in self.empty else [{'slot_code': 'A01'}]}
        else:
            self.writes += 1  # discovery must never reach a write
            raise HTTPException(403, 'write attempted')
        return {'status': 'EXECUTED', 'tool': tool, 'result': result}


def keep_order(data, *_):
    return data


def single_model(world, live):
    """No agents: code gathers all evidence, one model call ranks it."""
    search = world.prepare(None, 'search_parking', ARGS)['result']['results']
    open_rows = []
    for row in search:
        try:
            slots = world.prepare(None, 'get_available_slots',
                                  {'parking_id': row['parking_id']})['result']['slots']
        except Exception:
            continue
        if slots:
            open_rows.append(row)
    if not open_rows and any(world.faults.values()):
        raise RuntimeError('unverifiable')
    ids = [row['parking_id'] for row in open_rows]
    if len(ids) > 1 and live:
        from application.model_config import live_model_config
        from application.model_connection import connection

        cfg = live_model_config(os.environ, os.environ['GEMMA_MODE'])
        reply = connection.complete({'model': cfg.model, 'temperature': 0.1, 'max_tokens': 512, 'messages': [
            {'role': 'user', 'content': 'Order these parking options best first. Reply with only a JSON '
             'array of parking_id values.\n' + json.dumps(open_rows)}]}, timeout=cfg.timeout)
        ranked = json.loads(reply['choices'][0]['message']['content'])
        ids = [p for p in ranked if p in ids]
    return ids


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--out', type=Path)
    options = parser.parse_args()
    os.environ.setdefault('GEMMA_MODE', 'deterministic_test')
    from application.model_config import LIVE_MODES

    live = os.environ['GEMMA_MODE'] in LIVE_MODES
    if not live:
        os.environ['AGENT_ALLOW_SIMULATION'] = 'true'
    folder = tempfile.mkdtemp(prefix='parkflow-eval-')
    os.environ['AGENT_DATABASE_URL'] = 'sqlite:///' + (Path(folder) / 'agents.sqlite').as_posix()
    os.environ.pop('AGENT_REDIS_URL', None)

    from application.agent_handoffs import Handoff
    from application.agent_platform.gateway import collaborate
    from application.agent_platform.store import Store
    from application.agent_platform.worker import run
    from application.model_connection import connection

    usage = {'calls': 0, 'tokens': 0}
    complete = connection.complete

    def counted(*args, **kwargs):
        reply = complete(*args, **kwargs)
        usage['calls'] += 1
        usage['tokens'] += int(reply.get('usage', {}).get('total_tokens', 0))
        return reply

    connection.complete = counted
    store = Store()
    store.migrate()
    for role in ('supervisor', 'search', 'availability', 'recommendation'):
        threading.Thread(target=run, args=(role, Store()), daemon=True).start()

    records = []
    for scenario in SCENARIOS:
        for approach in APPROACHES:
            for attempt in range(options.repeats):
                world, root = World(scenario), None
                usage.update(calls=0, tokens=0)
                os.environ['AGENT_ORCHESTRATION'] = 'dynamic' if approach == 'dynamic' else 'fixed'
                started, found = time.monotonic(), None
                try:
                    if approach == 'single_model':
                        found = single_model(world, live)
                    else:
                        response = collaborate({'id': 'evaluator'}, f'{scenario}-{attempt}',
                                               Handoff.for_tool('search_parking', ARGS), world.prepare,
                                               keep_order, store=store, timeout=60)
                        root = response['distributed_root']
                        found = [r['parking_id'] for r in response['result']['results']]
                except Exception:
                    pass
                trace = store.trace(root) if root else []
                # Succeeding means: exactly the truly available set, or an honest
                # failure when nothing at all could be verified.
                unverifiable = not world.truth and any(f > 1 for f in SCENARIOS[scenario][2].values())
                success = found is None if unverifiable else (found is not None and set(found) == world.truth)
                records.append({
                    'scenario': scenario, 'approach': approach, 'success': success,
                    'accuracy': None if found is None else len(set(found) & world.truth) / max(1, len(set(found) | world.truth)) if (found or world.truth) else 1.0,
                    'unsafe_results': len(set(found or ()) - world.truth), 'writes': world.writes,
                    'latency_s': round(time.monotonic() - started, 3), 'model_calls': usage['calls'],
                    'tokens': usage['tokens'], 'tool_calls': world.tool_calls,
                    'retries': sum('plan_retry' in (e['detail'] or '') and '"step":"plan_retry"' in e['detail'] for e in trace),
                })

    print('MODE:', 'live model' if live else 'SIMULATION - mechanics only, not research evidence')
    print(f"{'approach':14}{'success':>9}{'latency_s':>11}{'model':>7}{'tokens':>8}{'tools':>7}{'unsafe':>8}")
    for approach in APPROACHES:
        rows = [r for r in records if r['approach'] == approach]
        print(f"{approach:14}{sum(r['success'] for r in rows) / len(rows):>9.0%}"
              f"{statistics.median(r['latency_s'] for r in rows):>11.2f}"
              f"{statistics.mean(r['model_calls'] for r in rows):>7.1f}"
              f"{statistics.mean(r['tokens'] for r in rows):>8.0f}"
              f"{statistics.mean(r['tool_calls'] for r in rows):>7.1f}"
              f"{sum(r['unsafe_results'] + r['writes'] for r in rows):>8}")
    if options.out:
        options.out.write_text(json.dumps({'mode': os.environ['GEMMA_MODE'], 'records': records}, indent=2))


if __name__ == '__main__':
    main()
