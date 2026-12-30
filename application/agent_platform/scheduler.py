"""Process-shared FIFO tickets for one model endpoint. No prompts persisted."""

from contextlib import contextmanager
import os, threading, time
from sqlalchemy import (
    Table,
    Column,
    String,
    Float,
    Integer,
    insert,
    update,
    select,
    delete,
    func,
)
from .store import M, uid

tickets = Table(
    "inference_tickets_v2",
    M,
    Column("id", String(36), primary_key=True),
    Column("role", String(32)),
    Column("priority", Integer),
    Column("created", Float),
    Column("expires", Float),
    Column("started", Float),
    Column("elapsed_ms", Integer),
    Column("state", String(15)),
    Column("tokens", Integer),
)


# A waiting ticket not polled for this long belonged to a process that died.
STALE_WAIT_SECONDS = 10


class QueueTimeout(TimeoutError):
    code = "INFERENCE_QUEUE_TIMEOUT"


def capacity():
    return max(1, min(4, int(os.getenv("GEMMA_PARALLEL", "1"))))


_local_ready = threading.Condition()
_local_active = 0


@contextmanager
def _local_slot(deadline, cancelled):
    """Admission inside one process when the shared agent store is not enabled."""
    global _local_active
    began = time.time()
    with _local_ready:
        while _local_active >= capacity():
            if cancelled is not None and cancelled.is_set():
                _raise_cancelled()
            if time.time() >= deadline:
                raise QueueTimeout("Inference queue deadline")
            _local_ready.wait(min(0.1, max(0.0, deadline - time.time())))
        _local_active += 1
    try:
        yield {"queue_ms": round(1000 * (time.time() - began))}
    finally:
        with _local_ready:
            _local_active -= 1
            _local_ready.notify_all()


def _raise_cancelled():
    from ..model_transport import InferenceCancelled
    raise InferenceCancelled()


@contextmanager
def slot(store, role, deadline, cancelled=None):
    if store is None:
        with _local_slot(deadline, cancelled) as usage:
            yield usage
        return
    key = uid()
    now = time.time()
    priority = 0 if role in {"planner", "booking", "payment"} else 1
    with store.engine.begin() as c:
        c.execute(delete(tickets).where(tickets.c.expires < now - 86400))
        c.execute(
            insert(tickets).values(
                id=key,
                role=role,
                priority=priority,
                created=now,
                expires=deadline,
                started=now,  # while WAITING this is the last time the owner polled
                state="WAITING",
            )
        )
    started = None
    usage = {}
    success = False
    try:
        while time.time() < deadline:
            if cancelled is not None and cancelled.is_set():
                _raise_cancelled()
            with store.engine.begin() as c:
                # Serialize competing admissions on SQLite and PostgreSQL.
                if c.dialect.name == "postgresql":
                    c.exec_driver_sql("SELECT pg_advisory_xact_lock(59153431)")
                else:
                    c.exec_driver_sql("BEGIN IMMEDIATE")
                c.execute(
                    update(tickets)
                    .where(
                        tickets.c.state.in_(["WAITING", "ACTIVE"]),
                        tickets.c.expires < time.time(),
                    )
                    .values(state="EXPIRED")
                )
                # A dead waiter at the head of the FIFO must not block everyone behind it.
                c.execute(
                    update(tickets)
                    .where(
                        tickets.c.state == "WAITING",
                        tickets.c.id != key,
                        tickets.c.started < time.time() - STALE_WAIT_SECONDS,
                    )
                    .values(state="EXPIRED")
                )
                c.execute(
                    update(tickets)
                    .where(tickets.c.id == key, tickets.c.state == "WAITING")
                    .values(started=time.time())
                )
                count = c.scalar(
                    select(func.count())
                    .select_from(tickets)
                    .where(tickets.c.state == "ACTIVE")
                )
                nxt = c.scalar(
                    select(tickets.c.id)
                    .where(tickets.c.state == "WAITING")
                    .order_by(tickets.c.priority, tickets.c.created, tickets.c.id)
                    .limit(1)
                )
                if count < capacity() and nxt == key:
                    started = time.time()
                    c.execute(
                        update(tickets)
                        .where(tickets.c.id == key)
                        .values(started=started, state="ACTIVE")
                    )
            if started:
                break
            time.sleep(0.1)
        if not started:
            raise QueueTimeout("Inference queue deadline")
        usage["queue_ms"] = round(1000 * (started - now))
        yield usage
        success = True
    finally:
        with store.engine.begin() as c:
            c.execute(
                update(tickets)
                .where(tickets.c.id == key)
                .values(
                    state="DONE" if success else "FAILED" if started else "QUEUE_TIMEOUT",
                    elapsed_ms=int(1000 * (time.time() - (started or now))),
                    tokens=usage.get("tokens"),
                )
            )


def metrics(store):
    with store.engine.connect() as c:
        return [
            dict(r)
            for r in c.execute(
                select(
                    tickets.c.role,
                    tickets.c.state,
                    func.count().label("requests"),
                    func.avg(tickets.c.elapsed_ms).label("average_ms"),
                    func.sum(tickets.c.tokens).label("tokens"),
                ).group_by(tickets.c.role, tickets.c.state)
            ).mappings()
        ]
