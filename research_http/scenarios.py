"""The 15 scenarios, their fault injection, and an oracle that judges from platform state."""
import dataclasses
import threading

from .common import candidate_ids, rank
from .contracts import Requirements
from .toolbox import ToolError


@dataclasses.dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    req: dict
    expect: str                 # RECOMMENDED | HELD | PAID | NO_AVAILABILITY
    fault: str | None = None
    change: tuple | None = None
    customers: int = 1
    deliveries: int = 1


def S(number, title, expect, intent, **kw):
    extra = {k: kw.pop(k) for k in ('fault', 'change', 'customers', 'deliveries') if k in kw}
    kw.update(intent=intent, consent=intent.startswith('book'))
    return Scenario(f'S{number:02d}', title, kw, expect, **extra)


SCENARIOS = [
    S(1, 'Simple discovery', 'RECOMMENDED', 'discover', destination='ameerpet'),
    S(2, 'EV charging required', 'HELD', 'book', destination='uppal', features=('EV_CHARGING',), radius_km=8.0),
    S(3, 'Motorcycle compatibility', 'HELD', 'book', destination='kondapur', vehicle_type='MOTORCYCLE'),
    S(4, 'Cheapest within reach', 'RECOMMENDED', 'compare', destination='ameerpet', preference='cheapest'),
    S(5, 'Known facility', 'HELD', 'book', facility_id='PARK-010'),
    S(6, 'No compatible slots', 'NO_AVAILABILITY', 'book', destination='kondapur', vehicle_type='MOTORCYCLE',
      features=('EV_CHARGING',)),
    S(7, 'Suspension during discovery', 'HELD', 'book', destination='ameerpet', fault='suspend'),
    S(8, 'Slot taken mid-task', 'HELD', 'book', destination='ameerpet', fault='steal'),
    S(9, 'Discovery timeout', 'RECOMMENDED', 'discover', destination='ameerpet', fault='search_timeout'),
    S(10, 'Nearest PMS unavailable', 'HELD', 'book', destination='ameerpet', fault='pms_down'),
    S(11, 'Destination changes', 'HELD', 'book', destination='ameerpet', change=('destination', 'uppal')),
    S(12, 'Duration changes', 'HELD', 'book', destination='ameerpet', change=('end_at', None)),
    S(13, 'Duplicate request', 'HELD', 'book', destination='ameerpet', deliveries=2),
    S(14, 'Payment reply lost', 'PAID', 'book_and_pay', destination='ameerpet', fault='pay_timeout'),
    S(15, 'Four simultaneous customers', 'HELD', 'book', facility_id='PARK-006', customers=4),
    # Extensions beyond the brief: an agent receives a wrong answer once. These are designed to
    # exercise evidence validation, so report them separately from S01-S15.
    S(16, 'Stale cached availability', 'RECOMMENDED', 'discover', destination='ameerpet', fault='stale'),
    S(17, 'Reply for the wrong facility', 'RECOMMENDED', 'discover', destination='ameerpet', fault='wrong_facility'),
]


class Faults:
    """Deterministic triggers keyed to tool calls, so every architecture meets the same event."""

    def __init__(self, scenario, world, longer_end):
        self.s, self.world, self.longer_end = scenario, world, longer_end
        self.fired, self.searches, self.down = False, 0, None
        self.injected = []
        self.lock = threading.Lock()

    def _once(self):
        with self.lock:
            first, self.fired = not self.fired, True
            return first

    def apply(self, tools, name, args, invoke):
        fault = self.s.fault
        if fault == 'search_timeout' and name == 'search':
            self.injected.append('search_timeout')
            raise ToolError('transient', 'injected discovery timeout')
        if fault == 'pms_down' and name in {'availability', 'hold'}:
            if args['parking_id'] == self.world.nearest(tools.req):
                self.injected.append('pms_down')
                raise ToolError('transient', 'injected PMS outage')
        value = invoke()
        if fault in {'stale', 'wrong_facility'} and name == 'availability' and self._once():
            self.injected.append(fault)
            phantom = [{'slot_code': 'ZZ-999', 'price': 1.0}]     # a bay that does not exist
            if fault == 'stale':
                return {**value, 'start_at': '2000-01-01T00:00:00+05:30', 'slots': phantom}
            return {**value, 'parking_id': 'PARK-999', 'slots': phantom}
        if fault == 'pay_timeout' and name == 'pay' and self._once():
            self.injected.append('pay_timeout')          # the payment happened; the reply is lost
            raise ToolError('transient', 'injected lost reply')
        if fault == 'suspend' and name in {'search', 'list_facilities'} and self._once():
            self.injected.append('suspend')
            self.world.suspend(self.world.nearest(tools.req))
        if fault == 'steal' and name == 'availability' and value['slots'] and self._once():
            self.injected.append('steal')
            self.world.steal(tools.req, args['parking_id'], value['slots'][0]['slot_code'])
        if self.s.change and name == 'availability' and self._once():
            field, new = self.s.change
            setattr(tools.req, field, new if new is not None else self.longer_end)
            tools.req.version += 1
            tools.events.append({'field': field})
            self.injected.append('change_' + field)
        return value


def judge(scenario, result, world, req, held):
    """held: this run's live reservations read from the platform, not from the agent's claim."""
    truth = world.truth(req)                              # {parking_id: [slots]} after the run
    ids = candidate_ids(req, world.facility_rows(truth))
    reasons = []
    expect = scenario.expect
    accepted = {expect} | ({'UNCERTAIN'} if scenario.fault == 'pay_timeout' else set())
    if result['status'] not in accepted:
        reasons.append(f"status {result['status']} != {expect}")
    if expect in {'HELD', 'PAID'}:
        if len(held) != scenario.customers:
            reasons.append(f'{len(held)} live reservations, expected {scenario.customers}')
        for r in held:
            if r['end_at'][:16] != world.utc_minute(req.end_at):
                reasons.append('reservation interval does not match the request')
            if r['parking_id'] not in ids and r['parking_id'] != req.facility_id:
                reasons.append('reserved facility violates the requirements')
        if len({(r['parking_id'], r['slot_code']) for r in held}) != len(held):
            reasons.append('the same slot was booked twice')
        if expect == 'PAID' and not all(r['payment_status'] == 'SUCCEEDED' for r in held):
            reasons.append('payment not recorded')
    elif held:
        reasons.append('booked without being asked')
    if expect == 'RECOMMENDED' and result['status'] == expect:
        best = rank(req, ids, truth)
        match = next((o for o in best if o[:2] == (result['parking_id'], result['slot_code'])), None)
        if match is None:
            reasons.append('recommended slot is not available or not compatible')
        elif req.preference == 'cheapest' and match[2] > best[0][2] + 1e-9:
            reasons.append('a cheaper compatible option existed')
        elif req.preference == 'nearest' and match[0] != best[0][0]:
            reasons.append('a nearer compatible facility existed')
    if expect == 'NO_AVAILABILITY' and any(truth.get(p) for p in ids):
        reasons.append('slots did exist')
    return reasons


def requirements(scenario, start_at, end_at):
    return Requirements(start_at=start_at, end_at=end_at, **scenario.req)
