"""Process-local inference circuit. A successful completion is the only readiness proof."""
import json
import os
import threading
import time
from collections import deque

from .model_config import live_model_config, LIVE_MODES
from .model_transport import (ModelUnavailable, InferenceCancelled, post_completion, correlation_id,
                              is_cancelled, log)

__all__ = ['ModelUnavailable', 'InferenceCancelled', 'ModelConnection', 'connection', 'execution_mode']

# A timeout only counts against the circuit when the model was given a fair budget.
FAIR_BUDGET_SECONDS = 10.0
PROBE_TIMEOUT_SECONDS = 20.0
PROBE_SKIP_AFTER_SUCCESS_SECONDS = 25.0


class ModelConnection:
    def __init__(self):
        self.lock = threading.Lock()
        self.failures = 0
        self.open_until = 0.0
        self.last_success = None
        self.last_error = None
        self.probing = False
        self.inflight = 0
        self.recent = deque(maxlen=200)  # numeric call metrics only, never prompts

    def status(self):
        with self.lock:
            age = None if self.last_success is None else round(time.time()-self.last_success, 1)
            return {'inference_verified': age is not None and age < 60 and self.failures == 0,
                    'last_success_age_seconds': age, 'failure_count': self.failures,
                    'circuit': 'open' if self.open_until > time.monotonic() else 'closed',
                    'error_category': self.last_error}

    def complete(self, body, timeout=12, *, cancelled=None, queue_ms=0, purpose='inference'):
        cfg = live_model_config(os.environ, os.getenv('GEMMA_MODE', ''))
        request_id = correlation_id()
        with self.lock:
            if self.open_until > time.monotonic() or self.probing:
                raise ModelUnavailable('Circuit open', 'MODEL_CIRCUIT_OPEN', request_id)
            probe = self.failures > 0
            if probe:
                self.probing = True  # one half-open trial at a time, bounded by its deadline
            self.inflight += 1
        started = time.monotonic()
        budget = min(timeout, cfg.timeout)
        deadline = started + budget
        metric = {'request_id': request_id, 'purpose': purpose, 'queue_ms': round(queue_ms),
                  'retries': 0, 'budget_s': round(budget, 1)}
        try:
            headers = {'Authorization': 'Bearer '+cfg.key, 'X-Request-ID': request_id}
            for attempt in range(2):
                try:
                    raw, first_byte_ms = post_completion(
                        cfg.url+'/chat/completions', headers, {**body, 'model': cfg.model},
                        deadline, cancelled)
                    break
                except ModelUnavailable as error:
                    # Only a failed connection is safe to repeat; the deadline is never reset.
                    if (attempt or error.code != 'MODEL_CONNECT_TIMEOUT' or deadline-time.monotonic() < 1
                            or is_cancelled(cancelled)):
                        raise
                    metric['retries'] = 1
                    time.sleep(.5)
            received = time.monotonic()
            try:
                result = json.loads(raw)
                if not isinstance(result, dict):
                    raise ValueError
            except ValueError:
                raise ModelUnavailable(code='MODEL_INVALID_JSON') from None
            if result.get('model') != cfg.model:
                raise ModelUnavailable(code='MODEL_WRONG_IDENTITY')
            choices = result.get('choices')
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise ModelUnavailable(code='MODEL_INVALID_JSON')
            with self.lock:
                self.failures = 0
                self.open_until = 0
                self.last_error = None
                self.last_success = time.time()
            usage = result.get('usage') or {}
            timings = result.get('timings') or {}
            metric.update(outcome='OK', first_byte_ms=first_byte_ms,
                          prompt_tokens=usage.get('prompt_tokens'),
                          completion_tokens=usage.get('completion_tokens'),
                          prompt_ms=timings.get('prompt_ms'),
                          tokens_per_second=timings.get('predicted_per_second'),
                          validation_ms=round((time.monotonic()-received)*1000, 1))
            return result
        except ModelUnavailable as error:
            error.request_id = request_id
            metric['outcome'] = error.code
            self._record_failure(error, budget, cfg.timeout)
            raise
        finally:
            metric['total_ms'] = round((time.monotonic()-started)*1000)
            with self.lock:
                self.inflight -= 1
                if probe:
                    self.probing = False
                self.recent.append(metric)
            log.log(20 if metric.get('outcome') == 'OK' else 30, 'inference %s',
                    json.dumps(metric, default=str))

    def _record_failure(self, error, budget, configured):
        if error.code in {'REQUEST_CANCELLED', 'WORKER_DEADLINE_EXCEEDED'}:
            return
        if error.code == 'MODEL_READ_TIMEOUT' and budget < min(FAIR_BUDGET_SECONDS, configured):
            return  # the caller ran out of time; that says nothing about the model
        if (error.code == 'MODEL_HTTP_ERROR' and error.status is not None
                and 400 <= error.status < 500 and error.status not in {408, 429}):
            return  # this request was bad, the model is not down
        with self.lock:
            self.failures += 1
            self.last_error = error.code
            self.open_until = time.monotonic() + min(60, 2**min(self.failures, 6))

    def probe(self, force=False):
        """Health check that never competes with real inference for the single model slot."""
        with self.lock:
            healthy = (self.failures == 0 and self.last_success is not None
                       and time.time()-self.last_success < PROBE_SKIP_AFTER_SUCCESS_SECONDS)
            busy = self.inflight > 0
        if busy or (healthy and not force):
            return healthy
        try:
            from .inference_budget import admitted
            with admitted('monitor', time.monotonic()+PROBE_TIMEOUT_SECONDS) as (usage, deadline):
                result = self.complete(
                    {'messages': [{'role': 'user', 'content': 'Reply with OK.'}],
                     'temperature': 0, 'max_tokens': 12,
                     'chat_template_kwargs': {'enable_thinking': False}},
                    timeout=max(.1, deadline-time.monotonic()), purpose='probe',
                    queue_ms=usage.get('queue_ms', 0))
            content = result['choices'][0].get('message', {}).get('content') or ''
            return bool(content.strip())
        except (ModelUnavailable, TimeoutError, ValueError, KeyError, IndexError, AttributeError):
            return False


connection = ModelConnection()


def execution_mode(workers_ready=False):
    mode = os.getenv('GEMMA_MODE', 'deterministic_test')
    if mode == 'deterministic_test':
        return 'TEST_SIMULATION'
    if mode in LIVE_MODES and connection.status()['inference_verified'] and workers_ready:
        return 'LIVE_MULTI_AGENT'
    return 'DEGRADED_NO_MODEL' if not connection.status()['inference_verified'] else 'DEGRADED_NO_WORKERS'
