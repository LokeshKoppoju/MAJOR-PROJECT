"""One bounded HTTP exchange with the model: true wall-clock deadline, cancellation, stable errors.

HTTPX timeouts apply to each socket operation, so on their own they cannot bound a
whole exchange. The request therefore runs on a private event loop that cancels it
(closing the connection) at the deadline or when the caller cancels.
"""
import asyncio
import logging
import threading
import time
import uuid

import httpx

log = logging.getLogger('parkflow.inference')
if not log.handlers:  # uvicorn does not configure application loggers
    log.addHandler(logging.StreamHandler())
    log.setLevel(logging.INFO)
    log.propagate = True

CONNECT_TIMEOUT = 10.0
RETRYABLE = frozenset({'MODEL_CONNECT_TIMEOUT', 'MODEL_READ_TIMEOUT', 'MODEL_HTTP_ERROR',
                       'MODEL_CIRCUIT_OPEN', 'INFERENCE_QUEUE_TIMEOUT'})


class ModelUnavailable(RuntimeError):
    """A failed inference. `code` is a stable category; the message carries no secrets."""

    def __init__(self, message='Authenticated inference unavailable', code='MODEL_HTTP_ERROR',
                 request_id=None, status=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.request_id = request_id or correlation_id()

    @property
    def retryable(self):
        if self.code == 'MODEL_HTTP_ERROR':
            return self.status is None or self.status in {408, 429} or self.status >= 500
        return self.code in RETRYABLE


class InferenceCancelled(ModelUnavailable):
    def __init__(self):
        super().__init__('Request cancelled', 'REQUEST_CANCELLED')


def correlation_id():
    from .observability import current_request_id
    return current_request_id() or uuid.uuid4().hex


def is_cancelled(cancelled):
    return cancelled is not None and cancelled.is_set()


async def _exchange(url, headers, payload, deadline, limit, started):
    remaining = max(.01, deadline - time.monotonic())
    timeout = httpx.Timeout(remaining, connect=min(remaining, CONNECT_TIMEOUT))
    async with httpx.AsyncClient(timeout=timeout, trust_env=False, follow_redirects=False) as client:
        async with client.stream('POST', url, headers=headers, json=payload) as response:
            first_byte_ms = round((time.monotonic() - started) * 1000)
            if response.status_code != 200:
                status = response.status_code
                code = 'MODEL_AUTH_ERROR' if status in {401, 403} else 'MODEL_HTTP_ERROR'
                raise ModelUnavailable(code=code, status=status)
            raw = bytearray()
            async for chunk in response.aiter_bytes():
                raw.extend(chunk)
                if len(raw) > limit:
                    raise ModelUnavailable(code='MODEL_RESPONSE_TOO_LARGE')
            return bytes(raw), first_byte_ms


async def _bounded(coroutine, deadline, cancelled):
    task = asyncio.ensure_future(coroutine)
    try:
        while True:
            if is_cancelled(cancelled):
                raise InferenceCancelled()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModelUnavailable(code='MODEL_READ_TIMEOUT')
            done, _ = await asyncio.wait({task}, timeout=min(.1, remaining))
            if done:
                return task.result()
    finally:
        if not task.done():
            task.cancel()
            try:
                await task
            except BaseException:  # the cancellation itself; the real outcome is already raised
                pass


def post_completion(url, headers, payload, deadline, cancelled=None, limit=65536):
    """Return (body bytes, ms to response headers). `deadline` is a time.monotonic() value."""
    if is_cancelled(cancelled):
        raise InferenceCancelled()
    started = time.monotonic()
    if deadline <= started:
        raise ModelUnavailable(code='WORKER_DEADLINE_EXCEEDED')

    def run():
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(_bounded(
                _exchange(url, headers, payload, deadline, limit, started), deadline, cancelled))
        finally:
            # HTTPX's streaming byte iterator is an async generator.  Closing the
            # loop directly can leave its aclose() coroutine un-awaited, notably
            # when a response is rejected early (for example, on the size limit).
            # Drain async-generator finalizers before closing the private loop.
            try:
                loop.run_until_complete(asyncio.wait_for(
                    loop.shutdown_asyncgens(), timeout=1.0))
            except asyncio.TimeoutError:
                log.warning('model transport async-generator cleanup exceeded 1 second')
            except Exception as cleanup_error:
                log.warning('model transport async-generator cleanup failed (%s)',
                            type(cleanup_error).__name__)
            finally:
                # Do not wait for the default executor here: a stuck DNS lookup
                # must not turn the request's bounded wall-clock deadline into an
                # unbounded shutdown wait.
                loop.close()

    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return run()
        # Called from inside an event loop: keep this blocking API safe.
        import contextvars
        box = {}
        context = contextvars.copy_context()

        def target():
            try:
                box['value'] = context.run(run)
            except BaseException as error:
                box['error'] = error
        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join()
        if 'error' in box:
            raise box['error']
        return box['value']
    except (httpx.ConnectTimeout, httpx.PoolTimeout):
        raise ModelUnavailable(code='MODEL_CONNECT_TIMEOUT') from None
    except httpx.ConnectError:
        raise ModelUnavailable(code='MODEL_CONNECT_TIMEOUT') from None
    except httpx.TimeoutException:
        raise ModelUnavailable(code='MODEL_READ_TIMEOUT') from None
    except (httpx.HTTPError, OSError):
        raise ModelUnavailable(code='MODEL_HTTP_ERROR') from None
