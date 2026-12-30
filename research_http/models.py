"""Model clients. Both AI architectures use the same client, settings and accounting.

`GemmaClient` calls a real OpenAI-compatible endpoint. `StubModel` is a
hand-written policy that only exercises the harness: its results say nothing
about any language model and must never be reported as research findings.
"""
import json
import math
import threading

import httpx


class ModelError(Exception):
    pass


class BaseModel:
    name = 'base'
    is_stub = False

    def __init__(self):
        self.calls, self.input_tokens, self.output_tokens = 0, 0, 0
        self._lock = threading.Lock()

    def ask(self, system, state, limit):
        with self._lock:
            if self.calls >= limit:
                raise ModelError('model call budget exhausted')
            self.calls += 1
        text = self._complete(system, json.dumps(state, sort_keys=True, default=str))
        start, end = text.find('{'), text.rfind('}')
        try:
            value = json.loads(text[start:end + 1])
        except ValueError:
            raise ModelError('model did not return JSON') from None
        if not isinstance(value, dict):
            raise ModelError('model did not return a JSON object')
        return value


class GemmaClient(BaseModel):
    def __init__(self, url, model, key='', timeout=60.0, seed=None):
        super().__init__()
        self.url, self.name, self.key, self.timeout, self.seed = url.rstrip('/'), model, key, timeout, seed

    def _complete(self, system, user):
        body = {'model': self.name, 'temperature': 0, 'max_tokens': 500,
                'chat_template_kwargs': {'enable_thinking': False},
                'messages': [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
        if self.seed is not None:
            body['seed'] = self.seed
        try:
            r = httpx.post(self.url + '/chat/completions', json=body, timeout=self.timeout, trust_env=False,
                           headers={'Authorization': 'Bearer ' + self.key} if self.key else {})
            r.raise_for_status()
            data = r.json()
            if data.get('model') != self.name:
                raise ModelError('endpoint served a different model')
            usage = data.get('usage') or {}
            with self._lock:
                self.input_tokens += usage.get('prompt_tokens', 0)
                self.output_tokens += usage.get('completion_tokens', 0)
            return data['choices'][0]['message']['content']
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelError(type(exc).__name__) from None


class StubModel(BaseModel):
    name = 'stub-policy (NOT a language model)'
    is_stub = True

    def _complete(self, system, user):
        state = json.loads(user)
        if state['role'] == 'planner':
            return json.dumps(self._plan(state))
        return json.dumps(self._act(state))

    @staticmethod
    def _plan(s):
        req = s['requirements']
        failure = s.get('failure', {})
        chain = ['location' if req['facility_id'] else 'discovery', 'availability', 'recommendation']
        if failure.get('tool') == 'hold':
            chain.append('verification')
        if req['intent'].startswith('book'):
            chain.append('booking')
        if req['intent'] == 'book_and_pay':
            chain.append('payment')
        return {'tasks': [{'agent': a, 'after': chain[:i][-1:]} for i, a in enumerate(chain)],
                'source': 'list_facilities' if failure.get('tool') == 'search' else 'search',
                'fanout': 3 if req['preference'] == 'nearest' else 8}

    @staticmethod
    def _act(s):
        """One next action from the visible history, as a single agent would."""
        req, history = s['requirements'], s['history']
        now = [h for h in history if h.get('version') == req['version']]
        held = next((h['value'] for h in history if h['tool'] == 'hold' and h['ok']), None)
        if held:
            if req['intent'] != 'book_and_pay':
                return {'finish': 'HELD', **held}
            if any(h['tool'] == 'booking_status' and h['ok'] and h['value']['payment_status'] == 'SUCCEEDED' for h in history) \
                    or any(h['tool'] == 'pay' and h['ok'] for h in history):
                return {'finish': 'PAID', **held}
            if any(h['tool'] == 'booking_status' for h in history):
                return {'finish': 'UNCERTAIN', **held}
            tool = 'booking_status' if any(h['tool'] == 'pay' for h in history) else 'pay'
            return {'tool': tool, 'args': {'reservation_id': held['reservation_id']}}
        found = next((h for h in reversed(now) if h['tool'] in {'search', 'facility', 'list_facilities'} and h['ok']), None)
        if not found:
            if req['facility_id']:
                return {'tool': 'facility', 'args': {'parking_id': req['facility_id']}}
            failed = any(h['tool'] == 'search' and not h['ok'] for h in now)
            return {'tool': 'list_facilities' if failed else 'search', 'args': {}}
        checked = {h['args']['parking_id']: h for h in now if h['tool'] == 'availability'}
        ids = s['candidates']
        for pid in ids[:3 if req['preference'] == 'nearest' else 8]:
            if pid not in checked:
                return {'tool': 'availability', 'args': {'parking_id': pid}}
        taken = {(h['args']['parking_id'], h['args']['slot_code']) for h in now if h['tool'] == 'hold' and not h['ok']}
        gone = {h['args']['parking_id'] for h in now if h['tool'] == 'hold' and h.get('error') == 'gone'}
        options = [(x['price'], ids.index(pid), pid, x['slot_code']) for pid, h in checked.items()
                   if h['ok'] and pid in ids and pid not in gone for x in h['value']['slots'] if (pid, x['slot_code']) not in taken]
        if not options:
            rest = [p for p in ids if p not in checked]
            return {'tool': 'availability', 'args': {'parking_id': rest[0]}} if rest else {'finish': 'NO_AVAILABILITY'}
        options.sort(key=lambda o: (o[0], o[1]) if req['preference'] == 'cheapest' else (o[1], o[0]))
        _, _, pid, slot = options[0]
        if req['intent'].startswith('book'):
            return {'tool': 'hold', 'args': {'parking_id': pid, 'slot_code': slot}}
        return {'finish': 'RECOMMENDED', 'parking_id': pid, 'slot_code': slot}
