"""Architecture A: conventional fixed pipeline. No planning, no agent selection, no replanning."""
from .common import candidate_ids, rank
from .contracts import outcome
from .toolbox import ToolError


def run(tools, model=None, flags=None):
    for _ in range(3):                                  # a changed request restarts the whole pipeline
        req = tools.req
        try:
            found, _ = tools.call('search') if req.destination else ([], 0)
            ids = candidate_ids(req, found)
            available = {}
            for pid in ids:
                try:
                    reply, _ = tools.call('availability', parking_id=pid)
                    available[pid] = reply['slots']
                except ToolError as exc:
                    if exc.kind == 'budget':
                        raise
                    continue                            # ordinary iteration over candidates
                if tools.events or (req.preference == 'nearest' and available[pid]):
                    break
            if tools.poll_events():
                continue
            options = rank(req, ids, available)
            if not options:
                return outcome('NO_AVAILABILITY')
            pid, slot, _ = options[0]
            if not req.intent.startswith('book'):
                return outcome('RECOMMENDED', pid, slot)
            for pid, slot, _ in options[:6]:             # ordinary "try the next one" on a clash
                try:
                    held, _ = tools.call('hold', parking_id=pid, slot_code=slot)
                    break
                except ToolError as exc:
                    if exc.kind not in {'conflict', 'gone'}:
                        raise
            else:
                return outcome('FAILED')
            rid = held['reservation_id']
            if req.intent != 'book_and_pay':
                return outcome('HELD', pid, slot, rid)
            try:
                tools.call('pay', reservation_id=rid)
                return outcome('PAID', pid, slot, rid)
            except ToolError:
                return outcome('UNCERTAIN', pid, slot, rid)
        except ToolError:
            return outcome('FAILED')
    return outcome('FAILED')
