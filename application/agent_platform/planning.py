"""Bounded planning for discovery.

Deterministic guards decide which steps are legal from the evidence so far.
The Supervisor's model chooses only when more than one step is legal. No step
can write, and every step consumes a budget, so a plan always terminates.
"""
BATCH = 4
MAX_ATTEMPTS = 2          # per facility
MAX_STEPS = 8             # availability delegations per request
ENOUGH = 3                # verified options that permit stopping early

VERIFY, RETRY, FINISH = "plan_verify", "plan_retry", "plan_finish"


def unchecked(ids, attempts):
    return [pid for pid in ids if not attempts.get(pid)]


def retryable(ids, attempts, failed):
    return [pid for pid in ids if pid in failed and attempts.get(pid, 0) < MAX_ATTEMPTS]


def legal_steps(ids, attempts, available, failed, steps):
    """Legal next steps, the deterministic default first."""
    if steps >= MAX_STEPS:
        return [FINISH]
    options = []
    if unchecked(ids, attempts):
        options.append(VERIFY)
    if retryable(ids, attempts, failed):
        options.append(RETRY)
    # Stopping with facilities unchecked is allowed only with enough real options.
    if not unchecked(ids, attempts) or len(available) >= ENOUGH:
        options.append(FINISH)
    return options


def batch_for(step, ids, attempts, failed):
    pool = unchecked(ids, attempts) if step == VERIFY else retryable(ids, attempts, failed)
    return pool[:BATCH]
