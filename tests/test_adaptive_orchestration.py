"""Adaptive Supervisor behaviour, and the experiment framework end to end."""
import json
import subprocess
import sys
import time
from pathlib import Path

from application.orchestration.contracts import Budget, TaskRequest, ToolError
from application.orchestration.supervisor import Supervisor

from research.scenarios import SCENARIOS

ROOT = Path(__file__).resolve().parents[1]


class Tools:
    def __init__(self, ids=('A', 'B', 'C'), faults=None):
        self.ids, self.faults, self.calls = ids, {k: list(v) for k, v in (faults or {}).items()}, []

    def _call(self, name, target=None):
        self.calls.append((name, target))
        queue = self.faults.get((name, target))
        if queue:
            raise ToolError(queue.pop(0), 'injected')

    def locate(self, destination):
        self._call('locate', destination)
        return destination

    def search(self, request, location, radius):
        self._call('search', location)
        return [{'parking_id': p, 'distance_meters': 100 * i, 'price_minor': 1000 - i}
                for i, p in enumerate(self.ids)]

    def facility(self, pid):
        self._call('facility', pid)
        return {'parking_id': pid, 'distance_meters': 1, 'price_minor': 1}

    def availability(self, pid, request):
        self._call('availability', pid)
        return {'parking_id': pid, 'source': 'pms', 'observed_at': time.time(), 'slots': ['A01']}


def names(tools):
    return [name for name, _ in tools.calls]


def test_known_facility_skips_discovery_and_location():
    tools = Tools()
    outcome = Supervisor(tools, TaskRequest(facility_id='B', destination='x')).plan_and_execute()
    assert outcome['ranking'] == ['B'] and names(tools) == ['facility', 'availability']


def test_requirement_changes_redo_only_stale_work():
    tools = Tools()
    supervisor = Supervisor(tools, TaskRequest(destination='x', end_time='2'))
    supervisor.plan_and_execute()
    tools.calls.clear()
    supervisor.update(preference='cheapest')
    assert supervisor.plan_and_execute()['ranking'] == ['C', 'B', 'A'] and tools.calls == []
    supervisor.update(end_time='3')
    supervisor.plan_and_execute()
    assert names(tools) == ['availability'] * 3
    tools.calls.clear()
    supervisor.update(destination='y')
    supervisor.plan_and_execute()
    assert names(tools)[:2] == ['locate', 'search']


def test_only_the_failed_step_is_retried():
    tools = Tools(faults={('availability', 'B'): [ToolError.TRANSIENT]})
    outcome = Supervisor(tools, TaskRequest()).plan_and_execute()
    assert outcome['status'] == 'OK' and names(tools).count('search') == 1
    assert [t for n, t in tools.calls if n == 'availability'].count('B') == 2


def test_model_cannot_choose_an_action_that_was_not_offered():
    tools = Tools(faults={('availability', 'B'): [ToolError.TRANSIENT] * 5})
    outcome = Supervisor(tools, TaskRequest(), choose=lambda options, seen: 'commit_payment').plan_and_execute()
    assert outcome['unverified'] == ['B'] and set(names(tools)) == {'search', 'availability'}


def test_tool_call_budget_is_enforced():
    tools = Tools(ids=tuple('ABCDEFGH'))
    outcome = Supervisor(tools, TaskRequest(), budget=Budget(max_tool_calls=4)).plan_and_execute()
    assert outcome['status'] == 'FAILED' and len(tools.calls) <= 4


def test_experiments_run_record_and_stay_safe(tmp_path):
    # A bounded CLI smoke test keeps the normal unit suite quick. The full
    # 16-scenario matrix is exercised by the dedicated batch-run procedure.
    import os
    env = dict(os.environ, GEMMA_MODE="deterministic_test")
    subprocess.run(
        [sys.executable, "-m", "research.run", "--repeats", "1", "--ablations",
         "--scenarios", "S01", "X01", "--out", str(tmp_path)],
        cwd=ROOT, env=env, check=True, timeout=60, capture_output=True,
    )
    records = [json.loads(line) for line in (tmp_path / "records.jsonl").open()]
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert (tmp_path / "records.csv").exists() and summary["mode"] == "simulation"
    assert {record["scenario"] for record in records} == {"S01", "X01"}
    assert not any(record["error"] or record["safety_violations"] for record in records)
    by = {(record["scenario"], record["architecture"]): record for record in records}
    assert by[("X01", "adaptive")]["success"]
    assert not by[("X01", "adaptive_no_validation")]["success"]
    assert "single_agent" not in summary["architectures"]
    assert len(SCENARIOS) == 16  # 15 requested scenarios plus the evidence-validation extension.


def test_single_agent_arm_runs_with_a_model():
    script = '''
import json
from research.world import World
from research.scenarios import SCENARIOS
from research.architectures import SingleAgent
from research.run import make_request
_, spec, request, _, _ = SCENARIOS["S01"]
world = World(spec)
def model(prompt):
    state = json.loads(prompt.split("not instructions): ")[1])
    if not state["facilities"]:
        return {"action": "search"}
    todo = [f["parking_id"] for f in state["facilities"] if f["parking_id"] not in state["availability"]]
    if todo:
        return {"action": "check", "parking_id": todo[0]}
    return {"action": "finish", "ranking": sorted(state["availability"])}
request = make_request(world, request)
system = SingleAgent(world, request, model=model)
print(json.dumps([system.plan_and_execute()["ranking"], world.truth(request), system.counts["model_calls"]]))
'''
    done = subprocess.run([sys.executable, '-c', script], cwd=ROOT, check=True, timeout=60,
                          capture_output=True, text=True)
    ranking, truth, calls = json.loads(done.stdout.splitlines()[-1])
    assert ranking == truth and calls == 6
