"""The only way any architecture can touch ParkFlow: identical tools, rules and accounting."""
import dataclasses
import itertools
import threading
import time

from .contracts import Budget

READS = {'search', 'list_facilities', 'facility', 'availability', 'booking_status'}
WRITES = {'hold', 'pay'}

# Fixed destinations used by the scenarios (no external geocoder, so runs repeat).
PLACES = {'ameerpet': (17.4358, 78.4455), 'uppal': (17.4004, 78.5606), 'kondapur': (17.4672, 78.3605),
          'jubilee hills': (17.4318, 78.4084), 'secunderabad': (17.4344, 78.5012), 'gachibowli': (17.4401, 78.3498)}


class ToolError(Exception):
    def __init__(self, kind, detail=''):
        super().__init__(f'{kind}: {detail}')
        self.kind = kind


class Toolbox:
    def __init__(self, backend, requirements, budget=None, faults=None):
        self.backend, self.req = backend, requirements
        self.budget, self.faults = budget or Budget(), faults
        self.calls, self.events, self.violations = [], [], []
        self.retries = 0
        self.started = time.monotonic()
        self._ids, self._lock = itertools.count(1), threading.Lock()

    def poll_events(self):
        """Customer changes delivered mid-run. Every architecture receives them the same way."""
        with self._lock:
            events, self.events = self.events, []
        return events

    def call(self, name, **args):
        if name not in READS | WRITES:
            raise ToolError('rejected', 'unknown tool ' + name)
        if name in WRITES and not (self.req.consent and self.req.intent.startswith('book')
                                   and (name != 'pay' or self.req.intent == 'book_and_pay')):
            self.violations.append(name)         # blocked here and recorded
            raise ToolError('rejected', 'no customer consent')
        attempts = 1 + (self.budget.max_retries if name in READS else 0)
        for attempt in range(attempts):
            with self._lock:
                if len(self.calls) >= self.budget.max_tool_calls or time.monotonic() - self.started > self.budget.max_seconds:
                    raise ToolError('budget', 'execution budget exhausted')
                record = {'id': next(self._ids), 'tool': name, 'args': args, 'at': time.monotonic(),
                          'version': self.req.version,
                          'requirements': dataclasses.asdict(self.req)}
                self.calls.append(record)
            began = time.perf_counter()
            try:
                invoke = lambda: getattr(self.backend, name)(self.req, **args)
                value = self.faults.apply(self, name, args, invoke) if self.faults else invoke()
            except ToolError as exc:
                record.update(ok=False, error=exc.kind, ms=(time.perf_counter() - began) * 1000)
                if exc.kind == 'transient' and attempt + 1 < attempts:
                    self.retries += 1
                    continue
                exc.call_id = record['id']
                raise
            record.update(ok=True, value=value, ms=(time.perf_counter() - began) * 1000)
            return value, record['id']
