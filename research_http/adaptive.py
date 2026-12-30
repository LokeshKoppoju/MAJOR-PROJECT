"""Architecture C: a Supervisor that plans a task graph, delegates, checks evidence and replans.

The model proposes which agents run and their dependencies. A validator accepts only
graphs that respect data dependencies and the customer's intent, so model text can
never add a booking or payment. In this domain those constraints leave little freedom
in ordering; the real choices are candidate source, search width and re-verification.
"""
import concurrent.futures
import dataclasses

from .common import candidate_ids, rank
from .contracts import AgentResult, outcome
from .models import ModelError
from .toolbox import ToolError
from application.orchestration.task_graph import validate_task_graph

SYSTEM = """You are the planning Supervisor of a parking system. Reply with one JSON object only:
{"tasks": [{"agent": NAME, "after": [NAMES]}], "source": "search"|"list_facilities", "fanout": 1-8}
Agents: location (the customer named a facility), discovery (find facilities), availability (check candidates),
recommendation (rank), verification (optional re-check of the chosen slot just before booking),
booking (only if intent is book or book_and_pay), payment (only if intent is book_and_pay).
Use exactly one of location or discovery. "after" lists agents that must finish first.
source: list_facilities if search has failed. fanout: facilities checked in parallel (more when comparing price).
Add verification when earlier information may be stale or a previous attempt failed."""

NEEDS = {'location': (), 'discovery': (), 'availability': ('source',), 'recommendation': ('availability',),
         'verification': ('recommendation',), 'booking': ('recommendation',), 'payment': ('booking',)}


@dataclasses.dataclass(frozen=True)
class Flags:
    """replanning: ask the planner for a new strategy after a failure.
    recovery: carry on after a failed task (skip a facility, try another slot, verify a payment)."""
    replanning: bool = True
    evidence_validation: bool = True
    recovery: bool = True
    parallel: bool = True


def validate_plan(plan, req):
    """Validate the model plan using the same graph contract as Lara's app Supervisor."""
    try:
        graph = validate_task_graph(plan, intent=req.intent,
                                    facility_known=bool(req.facility_id), planner_mode="research_http")
    except (TypeError, ValueError) as exc:
        raise ModelError(str(exc) or "planner returned an invalid plan") from None
    return {"order": list(graph.order), "source": graph.source, "fanout": graph.fanout}


class Supervisor:
    def __init__(self, tools, model, flags):
        self.t, self.model, self.flags = tools, model, flags
        self.results, self.excluded, self.taken, self.plans = [], set(), set(), []
        self.facilities, self.available, self.verified, self.plan = [], {}, None, None

    # ----- delegation -----------------------------------------------------------------------
    def delegate(self, agent, tool, **args):
        task_id, version = f't{len(self.results) + 1}', self.t.req.version
        if len(self.results) >= self.t.budget.max_agent_calls:
            result = AgentResult(task_id, agent, 'failed', {}, [], version, error='budget')
        else:
            try:
                value, call_id = self.t.call(tool, **args)
                result = AgentResult(task_id, agent, 'ok', {'tool': tool, 'args': args, 'value': value},
                                     [call_id], version)
            except ToolError as exc:
                result = AgentResult(task_id, agent, 'failed', {'tool': tool, 'args': args},
                                     [getattr(exc, 'call_id', None)], version, error=exc.kind)
        self.results.append(result)
        return result

    def valid(self, result):
        """Supported by a successful call, current, and actually answering the question asked."""
        if not self.flags.evidence_validation:
            return True
        req, value = self.t.req, result.result['value']
        record = next((c for c in self.t.calls if c['id'] in result.evidence), None)
        if result.requirements_version != req.version or not record or not record.get('ok') \
                or record['value'] != value or record['args'] != result.result['args']:
            return False
        if result.result['tool'] == 'availability':
            return (value['parking_id'] == result.result['args']['parking_id']
                    and (value['start_at'], value['end_at']) == (req.start_at, req.end_at))
        return True

    # ----- planning -------------------------------------------------------------------------
    def replan(self, failure=None):
        state = {'role': 'planner', 'requirements': dataclasses.asdict(self.t.req), 'failure': failure or {},
                 'completed': [{'agent': r.agent, 'status': r.status, 'error': r.error} for r in self.results[-10:]]}
        self.plan = validate_plan(self.model.ask(SYSTEM, state, self.t.budget.max_model_calls), self.t.req)
        self.plans.append(self.plan)

    def apply_changes(self):
        changed = False
        for event in self.t.poll_events():
            changed = True
            self.available, self.taken, self.verified = {}, set(), None
            if event['field'] in {'destination', 'facility_id', 'features', 'vehicle_type'}:
                self.facilities, self.excluded = [], set()   # otherwise discovered facilities stay valid
                self.replan({'tool': 'customer_change', 'field': event['field']})
        return changed

    def recheck(self, failure):
        if self.flags.replanning:
            self.replan(failure)

    # ----- agents ---------------------------------------------------------------------------
    def discover(self, agent):
        source = 'facility' if agent == 'location' else self.plan['source']
        args = {'parking_id': self.t.req.facility_id} if agent == 'location' else {}
        result = self.delegate(agent, source, **args)
        if result.status == 'ok' and self.valid(result):
            value = result.result['value']
            self.facilities = [value] if agent == 'location' else value
            return True
        if not self.flags.replanning or result.error == 'budget':
            return False
        previous = self.plan['source']
        self.replan({'tool': source, 'error': result.error or 'invalid'})
        return self.plan['source'] != previous and self.discover(agent)

    def ids(self):
        return [p for p in candidate_ids(self.t.req, self.facilities) if p not in self.excluded]

    def check(self):
        """Availability agents, one per candidate. Returns False if a failure must end the run."""
        req, ids = self.t.req, self.ids()
        while True:
            pending = [p for p in ids if p not in self.available and p not in self.excluded]
            enough = (any(rank(req, ids, self.available)) if req.preference == 'nearest'
                      else len(self.available) >= min(self.plan['fanout'], len(ids)))
            if not pending or enough or self.t.events:
                return True
            batch = pending[:self.plan['fanout']]
            task = lambda pid: self.delegate('availability', 'availability', parking_id=pid)
            if self.flags.parallel and len(batch) > 1:
                with concurrent.futures.ThreadPoolExecutor(self.t.budget.max_parallel) as pool:
                    results = list(pool.map(task, batch))
            else:
                results = [task(p) for p in batch]
            for pid, result in zip(batch, results):
                if result.status == 'ok' and self.valid(result):
                    self.available[pid] = result.result['value']['slots']
                    continue
                if result.error == 'budget':
                    return False
                if self.t.req.version != result.requirements_version:
                    continue
                if not self.flags.recovery:
                    return False
                if result.status == 'ok':                 # rejected evidence: ask once more
                    again = task(pid)
                    if again.status == 'ok' and self.valid(again):
                        self.available[pid] = again.result['value']['slots']
                        continue
                self.excluded.add(pid)

    def best(self):
        return [o for o in rank(self.t.req, self.ids(), self.available) if o[:2] not in self.taken]

    def pay(self, pid, slot, rid):
        paid = self.delegate('payment', 'pay', reservation_id=rid)
        if paid.status == 'ok':
            return outcome('PAID', pid, slot, rid)
        if self.flags.recovery:                           # never repeat a payment; ask what happened
            seen = self.delegate('monitoring', 'booking_status', reservation_id=rid)
            if seen.status == 'ok' and self.valid(seen) and seen.result['value']['payment_status'] == 'SUCCEEDED':
                return outcome('PAID', pid, slot, rid)
        return outcome('UNCERTAIN', pid, slot, rid)

    def none_found(self):
        return outcome('NO_AVAILABILITY' if not self.excluded or self.available else 'FAILED')

    # ----- execution ------------------------------------------------------------------------
    def run(self):
        self.replan()
        for _ in range(10):                               # bounded supervision cycles
            self.apply_changes()
            result = self.execute_plan()
            if result is not None:
                return result
        return outcome('FAILED')

    def execute_plan(self):
        """Run the planned tasks in order. None means state changed and the plan must be run again."""
        option = None
        for agent in list(self.plan['order']):
            if agent in {'location', 'discovery'}:
                if not self.facilities and not self.discover(agent):
                    return outcome('FAILED')
            elif agent == 'availability':
                if not self.check():
                    return outcome('FAILED')
            elif agent == 'recommendation':
                if self.t.events:
                    return None
                options = self.best()
                if not options:
                    return self.none_found()
                option = options[0][:2]
                self.results.append(AgentResult(f't{len(self.results) + 1}', agent, 'ok', {'choice': option},
                                                [], self.t.req.version))
            elif agent == 'verification':
                seen = self.delegate('verification', 'availability', parking_id=option[0])
                if seen.status != 'ok' or not self.valid(seen) or \
                        option[1] not in {s['slot_code'] for s in seen.result['value']['slots']}:
                    if not self.flags.recovery:
                        return outcome('FAILED')
                    self.taken.add(option)
                    return None
            elif agent == 'booking':
                if self.t.events:
                    return None
                held = self.delegate('booking', 'hold', parking_id=option[0], slot_code=option[1])
                if held.status == 'ok':
                    rid = held.result['value']['reservation_id']
                    if self.t.req.intent == 'book_and_pay':
                        return self.pay(*option, rid)
                    return outcome('HELD', *option, rid)
                if not self.flags.recovery or held.error not in {'conflict', 'gone'}:
                    return outcome('FAILED')              # an unknown write outcome is never retried
                if held.error == 'gone':
                    self.excluded.add(option[0])
                else:
                    self.taken.add(option)
                self.recheck({'tool': 'hold', 'error': held.error})
                return None
        if self.t.req.intent.startswith('book'):
            return outcome('FAILED')
        return outcome('RECOMMENDED', *option)


def run(tools, model, flags=None):
    supervisor = Supervisor(tools, model, flags or Flags())
    try:
        result = supervisor.run()
    except ModelError:
        result = outcome('FAILED')                        # no silent scripted substitute for the model
    tools.agent_trace = [dataclasses.asdict(r) for r in supervisor.results]
    tools.plan_trace = supervisor.plans
    return result
