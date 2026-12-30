"""Admission to model capacity and the per-turn budget shared by every stage of a Lara turn."""
import contextlib
import contextvars
import os
import time

from .model_transport import ModelUnavailable, InferenceCancelled, is_cancelled

_turn = contextvars.ContextVar('parkflow_lara_turn', default=None)


@contextlib.contextmanager
def lara_turn(cancelled=None):
    """Bind one turn: cancellation, an end-to-end model budget and a model-call count."""
    if _turn.get() is not None:
        yield _turn.get()
        return
    from .model_config import lara_planning_timeout
    turn = {'cancelled': cancelled, 'budget': lara_planning_timeout(os.environ),
            'deadline': None, 'model_calls': 0}
    token = _turn.set(turn)
    try:
        yield turn
    finally:
        _turn.reset(token)


def current_turn():
    return _turn.get()


def deadline_for(seconds):
    """Monotonic deadline for one stage, never later than the turn's shared deadline."""
    deadline = time.monotonic() + seconds
    turn = _turn.get()
    if turn is None:
        return deadline
    if turn['deadline'] is None:  # the model budget starts at the first model stage
        turn['deadline'] = time.monotonic() + turn['budget']
    return min(deadline, turn['deadline'])


@contextlib.contextmanager
def admitted(role, deadline, cancelled=None):
    """Wait for a model slot. Queue time is spent from the same deadline as inference."""
    from .agent_platform.scheduler import slot
    turn = _turn.get()
    cancelled = cancelled or (turn or {}).get('cancelled')
    if is_cancelled(cancelled):
        raise InferenceCancelled()
    store = None
    if os.getenv('AGENT_PLATFORM_ENABLED', '').strip().lower() == 'true' and os.getenv('GEMMA_MODE') != 'deterministic_test':
        from .agent_platform.store import Store
        store = Store()
    wall_deadline = time.time() + (deadline - time.monotonic())
    with slot(store, role, wall_deadline, cancelled=cancelled) as usage:
        if time.monotonic() >= deadline:
            raise ModelUnavailable(code='INFERENCE_QUEUE_TIMEOUT')
        if turn is not None and role != 'monitor':
            turn['model_calls'] += 1
        yield usage, deadline
