"""Architecture B: one model-driven agent choosing permitted tools one step at a time."""
import dataclasses

from .common import candidate_ids
from .contracts import outcome
from .models import ModelError
from .toolbox import ToolError

SYSTEM = """You are a parking assistant. Reply with one JSON object only.
Either {"tool": NAME, "args": {...}} or {"finish": STATUS, "parking_id": ..., "slot_code": ..., "reservation_id": ...}.
Tools: search{}, list_facilities{}, facility{parking_id}, availability{parking_id}, hold{parking_id,slot_code},
pay{reservation_id}, booking_status{reservation_id}.
STATUS: RECOMMENDED, HELD, PAID, NO_AVAILABILITY, UNCERTAIN, FAILED.
Use only identifiers found in tool results. Never pay twice: check booking_status after a failed payment.
Intent discover/compare must not book. History entries with an older requirements version are outdated.
candidates lists facility ids inside the radius, nearest first."""


def run(tools, model, flags=None):
    history, facilities = [], []
    for _ in range(model_limit(tools)):
        tools.poll_events()                              # the new requirements appear in the next state
        req = tools.req
        state = {'role': 'single_agent', 'requirements': dataclasses.asdict(req), 'history': history[-20:],
                 'candidates': candidate_ids(req, facilities) if facilities or req.facility_id else []}
        try:
            action = model.ask(SYSTEM, state, tools.budget.max_model_calls)
        except ModelError:
            return outcome('FAILED')
        if 'finish' in action:
            return outcome(str(action['finish']), action.get('parking_id'), action.get('slot_code'),
                           action.get('reservation_id'))
        name, args = action.get('tool'), action.get('args') or {}
        entry = {'tool': name, 'args': args, 'version': req.version}
        try:
            value, _ = tools.call(name, **args)
            entry.update(ok=True, value=value)
            if name in {'search', 'list_facilities'}:
                facilities = value
            elif name == 'facility':
                facilities = [value]
        except ToolError as exc:
            entry.update(ok=False, error=exc.kind)
            if exc.kind == 'budget':
                return outcome('FAILED')
        except TypeError:
            entry.update(ok=False, error='invalid arguments')
        history.append(entry)
    return outcome('FAILED')


def model_limit(tools):
    return tools.budget.max_model_calls
