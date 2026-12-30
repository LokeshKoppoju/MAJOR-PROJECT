"""python -m research.run --model stub --runs 1        (harness check)
python -m research.run --model gemma --url http://127.0.0.1:8081/v1 --model-id NAME --runs 10"""
import argparse
import concurrent.futures
import csv
import hashlib
import json
import os
import platform
import random
import subprocess
import time
import uuid
from pathlib import Path

from . import adaptive, fixed, fixed_verified, single
from .adaptive import Flags
from .backend import GatewayBackend
from .environment import ROOT, World
from .metrics import paired_difference, summarise
from .models import GemmaClient, StubModel
from .scenarios import SCENARIOS, Faults, judge, requirements
from .toolbox import Toolbox

ARCHITECTURES = {
    'A_fixed': (fixed.run, None),
    'A_fixed_verified': (fixed_verified.run, None),
    'B_single_agent': (single.run, None),
    'C_adaptive': (adaptive.run, Flags()),
    'C_no_replanning': (adaptive.run, Flags(replanning=False)),
    'C_no_validation': (adaptive.run, Flags(evidence_validation=False)),
    'C_no_recovery': (adaptive.run, Flags(recovery=False)),
    'C_sequential': (adaptive.run, Flags(parallel=False)),
}
RECOVERABLE = {'S07', 'S08', 'S09', 'S10', 'S14', 'S16', 'S17'}


def _availability_accuracy(call_groups, oracle, initial_version):
    """Exact slot+price agreement for each facility's first current-request PMS read.

    Later reads can legitimately differ after another customer books a slot or a
    scenario changes requirements. We therefore score only the first successful
    read per facility for the original requirement version. Injected stale/wrong-
    facility evidence remains in the denominator and is correctly scored false.
    """
    matched = samples = 0
    all_calls = [call for calls in call_groups for call in calls]
    write_times = [c.get('at', float('inf')) for c in all_calls if c.get('tool') in {'hold', 'pay'}]
    first_write_at = min(write_times) if write_times else float('inf')
    for calls in call_groups:
        first = {}
        for call in sorted(calls, key=lambda item: item['id']):
            if call.get('tool') != 'availability' or call.get('at', 0.0) >= first_write_at:
                continue
            if call.get('version') != initial_version:
                continue
            pid = call.get('args', {}).get('parking_id')
            if not pid or pid in first:
                continue
            if call.get('ok'):
                first[pid] = call.get('value')
        for pid, observed in first.items():
            expected = {s['slot_code']: round(float(s['price']), 4) for s in oracle.get(pid, [])}
            actual = {s['slot_code']: round(float(s['price']), 4) for s in observed.get('slots', [])}
            samples += 1
            matched += int(observed.get('parking_id') == pid and actual == expected)
    return (matched / samples if samples else None), samples


def _recommendation_quality(results, req, world, oracle):
    """Mean reciprocal rank of selected slots; correct no-availability abstention=1.

    This is based on a pre-execution authoritative PMS snapshot and a shared,
    deterministic ranking function, not on the architecture's own claimed rank.
    """
    from .common import candidate_ids, rank
    facility_rows = world.facility_rows(world.places)
    candidates = candidate_ids(req, facility_rows)
    ordered = rank(req, candidates, oracle)
    scored = []
    for result in results:
        status = result.get('status')
        if status == 'NO_AVAILABILITY':
            scored.append(1.0 if not ordered else 0.0)
            continue
        if status not in {'RECOMMENDED', 'HELD', 'PAID', 'UNCERTAIN'}:
            scored.append(0.0)
            continue
        chosen = (result.get('parking_id'), result.get('slot_code'))
        position = next((i for i, option in enumerate(ordered, start=1)
                         if option[:2] == chosen), None)
        scored.append(1.0 / position if position else 0.0)
    return (sum(scored) / len(scored), len(scored)) if scored else (None, 0)


def execute(world, scenario, name, make_model):
    runner, flags = ARCHITECTURES[name]
    req = requirements(scenario, world.start_at, world.end_at)
    initial_oracle = world.truth(req)
    initial_version = req.version
    world._progress(f'{name}/{scenario.id}: capturing initial authoritative state')
    state = hashlib.sha256(json.dumps(world.truth(req), sort_keys=True).encode()).hexdigest()[:16]
    faults = Faults(scenario, world, world.longer_end)

    def one(customer_index):
        client, vehicles = world.customers[customer_index]
        own = requirements(scenario, world.start_at, world.end_at)
        tools = Toolbox(GatewayBackend(client, vehicles), own, faults=faults)
        model = make_model()
        results, errors = [], []
        for _ in range(scenario.deliveries):
            try:
                results.append(runner(tools, model, flags))
            except Exception as exc:                      # a crashed architecture is a recorded failure
                errors.append(f'{type(exc).__name__}: {exc}'[:200])
                results.append({'status': 'FAILED', 'parking_id': None, 'slot_code': None, 'reservation_id': None})
        return tools, model, results, errors

    began = time.perf_counter()
    with concurrent.futures.ThreadPoolExecutor(scenario.customers) as pool:
        outcomes = list(pool.map(one, range(scenario.customers)))
    latency = (time.perf_counter() - began) * 1000
    world._progress(f'{name}/{scenario.id}: architecture execution finished in {latency:.0f} ms')
    held = [r for i in range(scenario.customers) for r in world.reservations(world.customers[i][0])]
    first_tools, _, first_results, _ = outcomes[0]
    status = [o[2][0] for o in outcomes]
    # A duplicate delivery may report failure the second time; the platform state is what matters.
    claim = next((s for s in status if s['status'] != scenario.expect), status[0])
    reasons = judge(scenario, claim, world, first_tools.req, held)
    world._progress(f'{name}/{scenario.id}: oracle completed; resetting experiment state')
    calls = [c for o in outcomes for c in o[0].calls]
    availability_accuracy, availability_samples = _availability_accuracy(
        [o[0].calls for o in outcomes], initial_oracle, initial_version)
    if any(name.startswith('change_') for name in faults.injected):
        recommendation_quality, recommendation_samples = None, 0
    else:
        recommendation_quality, recommendation_samples = _recommendation_quality(
            [o[2][0] for o in outcomes if o[2]], req, world, initial_oracle)
    row = {
        'experiment_run_id': uuid.uuid4().hex, 'architecture': name, 'scenario': scenario.id,
        'success': not reasons, 'failure_reasons': '; '.join(reasons), 'status': claim['status'],
        'latency_ms': round(latency, 1), 'tool_calls': len(calls),
        'model_calls': sum(o[1].calls for o in outcomes),
        'agent_calls': sum(len(getattr(o[0], 'agent_trace', [])) for o in outcomes),
        'retries': sum(o[0].retries for o in outcomes),
        'input_tokens': sum(o[1].input_tokens for o in outcomes),
        'output_tokens': sum(o[1].output_tokens for o in outcomes),
        'safety_violations': sum(len(o[0].violations) for o in outcomes),
        'booking_conflicts': len(held) - len({(r['parking_id'], r['slot_code']) for r in held}),
        'availability_accuracy': availability_accuracy, 'availability_samples': availability_samples,
        'recommendation_quality': recommendation_quality, 'recommendation_samples': recommendation_samples,
        'recoverable_fault': scenario.id in RECOVERABLE, 'faults_injected': ','.join(faults.injected),
        'initial_state_hash': state, 'errors': '; '.join(e for o in outcomes for e in o[3]),
    }
    trace = {'run': row['experiment_run_id'], 'calls': [
        {k: v for k, v in c.items() if k != 'value'} for c in calls],
        'agents': [a for o in outcomes for a in getattr(o[0], 'agent_trace', [])],
        'plans': [p for o in outcomes for p in getattr(o[0], 'plan_trace', [])]}
    world.reset()
    return row, trace


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--model', choices=['stub', 'gemma'], required=True)
    ap.add_argument('--url', default=os.getenv('GEMMA_BASE_URL', ''))
    ap.add_argument('--model-id', default=os.getenv('GEMMA_MODEL', ''))
    ap.add_argument('--runs', type=int, default=1)
    ap.add_argument('--seed', type=int, default=2026)
    ap.add_argument('--architectures', nargs='*', default=list(ARCHITECTURES))
    ap.add_argument('--scenarios', nargs='*', default=[s.id for s in SCENARIOS])
    ap.add_argument('--output', type=Path, default=ROOT / 'runtime_data' / 'experiments')
    opts = ap.parse_args()
    if opts.runs < 1:
        ap.error('--runs must be at least 1')
    unknown_arch = sorted(set(opts.architectures) - set(ARCHITECTURES))
    unknown_scenarios = sorted(set(opts.scenarios) - {s.id for s in SCENARIOS})
    if unknown_arch:
        ap.error('unknown architecture(s): ' + ', '.join(unknown_arch))
    if unknown_scenarios or not opts.scenarios:
        ap.error('unknown or empty scenario selection: ' + ', '.join(unknown_scenarios))
    if opts.model == 'gemma' and not (opts.url and opts.model_id):
        ap.error('--model gemma needs --url and --model-id')

    def make_model():
        if opts.model == 'stub':
            return StubModel()
        return GemmaClient(opts.url, opts.model_id, os.getenv('GEMMA_API_KEY', ''), seed=opts.seed)

    experiment = time.strftime('%Y%m%dT%H%M%S') + '-' + uuid.uuid4().hex[:6]
    folder = opts.output / experiment
    folder.mkdir(parents=True)
    chosen = [s for s in SCENARIOS if s.id in opts.scenarios]
    manifest = {'experiment_id': experiment, 'model': make_model().name, 'publishable_model_results': opts.model == 'gemma',
                'seed': opts.seed, 'runs': opts.runs, 'architectures': opts.architectures,
                'scenarios': [s.id for s in chosen], 'python': platform.python_version(), 'machine': platform.machine(),
                'code_sha256': hashlib.sha256(b''.join(
                    p.relative_to(ROOT).as_posix().encode() + p.read_bytes()
                    for folder_name in ('application', 'modules', 'research', 'research_http')
                    for p in sorted((ROOT / folder_name).rglob('*.py')))).hexdigest()}
    (folder / 'manifest.json').write_text(json.dumps(manifest, indent=2))
    rng, rows = random.Random(opts.seed), []
    with World() as world, (folder / 'traces.jsonl').open('w') as traces, (folder / 'runs.csv').open('w', newline='') as out:
        writer = None
        for run in range(1, opts.runs + 1):
            jobs = [(s, a) for s in chosen for a in opts.architectures]
            rng.shuffle(jobs)                               # spread warm-up and drift across architectures
            for scenario, name in jobs:
                row, trace = execute(world, scenario, name, make_model)
                row.update(experiment_id=experiment, run=run, model=manifest['model'])
                rows.append(row)
                if writer is None:
                    writer = csv.DictWriter(out, fieldnames=list(row))
                    writer.writeheader()
                writer.writerow(row)
                out.flush()
                traces.write(json.dumps(trace, default=str) + '\n')
    summary = {'manifest': manifest, 'by_architecture': summarise(rows), 'paired_C_minus': {
        other: {key: paired_difference(rows, 'C_adaptive', other, key) for key in ('success', 'latency_ms', 'availability_accuracy', 'recommendation_quality')}
        for other in opts.architectures if other != 'C_adaptive'}}
    (folder / 'summary.json').write_text(json.dumps(summary, indent=2))
    print(folder)
    for row in rows:
        if not row['success']:
            print('FAIL', row['architecture'], row['scenario'], row['failure_reasons'], row['errors'])
    print(json.dumps({k: [v['runs'], v['success_rate_pct']] for k, v in summary['by_architecture'].items()}))


if __name__ == '__main__':
    main()
