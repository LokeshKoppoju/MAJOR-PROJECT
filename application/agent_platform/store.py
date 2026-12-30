"""SQL durable queue, leases and evidence journal. Redis is a delivery accelerator.
The queued task row is the transactional outbox; publishing is replayable.
"""

import json, os, time, uuid, logging
from .contracts import Envelope, REGISTRY

logger = logging.getLogger(__name__)
from pathlib import Path
from sqlalchemy import (
    create_engine,
    MetaData,
    Table,
    Column,
    String,
    Text,
    Float,
    Integer,
    select,
    update,
    insert,
    and_,
    or_,
    func,
)
from sqlalchemy.exc import IntegrityError

M = MetaData()
tasks = Table(
    "agent_tasks_v1",
    M,
    Column("id", String(36), primary_key=True),
    Column("root", String(36), nullable=False, index=True),
    Column("parent", String(36)),
    Column("role", String(32), nullable=False, index=True),
    Column("actor", String(128), nullable=False),
    Column("payload", Text, nullable=False),
    Column("state", String(24), nullable=False, index=True),
    Column("created", Float, nullable=False),
    Column("deadline", Float, nullable=False),
    Column("lease", Float, nullable=False, default=0),
    Column("worker", String(100)),
    Column("attempt", Integer, nullable=False, default=0),
    Column("result", Text),
    Column("error", String(100)),
)
tools = Table(
    "agent_tool_requests_v1",
    M,
    Column("id", String(36), primary_key=True),
    Column("root", String(36), nullable=False, index=True),
    Column("task", String(36), nullable=False),
    Column("operation", String(40), nullable=False),
    Column("payload", Text, nullable=False),
    Column("state", String(24), nullable=False),
    Column("result", Text),
    Column("error", String(100)),
)
events = Table(
    "agent_events_v1",
    M,
    Column("id", String(36), primary_key=True),
    Column("root", String(36), nullable=False, index=True),
    Column("task", String(36)),
    Column("role", String(32)),
    Column("event", String(40)),
    Column("worker", String(100)),
    Column("at", Float, nullable=False),
    Column("detail", Text),
)
workers = Table(
    "agent_workers_v1",
    M,
    Column("id", String(100), primary_key=True),
    Column("role", String(32)),
    Column("seen", Float, nullable=False),
)

outbox = Table(
    "agent_outbox_v2",
    M,
    Column("id", String(36), primary_key=True),
    Column("role", String(32), index=True),
    Column("body", Text),
    Column("published", Float),
)
inbox = Table(
    "agent_inbox_v2",
    M,
    Column("id", String(36), primary_key=True),
    Column("task", String(36)),
    Column("accepted", Float),
    Column("worker", String(100)),
)
dead = Table(
    "agent_dead_v2",
    M,
    Column("id", String(36), primary_key=True),
    Column("role", String(32)),
    Column("at", Float),
    Column("reason", String(100)),
)


def dump(x):
    return json.dumps(x, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def decode(x):
    return json.loads(x) if x else None


def uid():
    return str(uuid.uuid4())


def stable(parent, label):
    return str(uuid.uuid5(uuid.UUID(parent), label))


class Store:
    def __init__(self, url=None):
        path = (
            Path(os.getenv("APP_DATABASE", "runtime_data/users.sqlite"))
            .resolve()
            .parent
            / "agent_platform.sqlite"
        )
        url = url or os.getenv("AGENT_DATABASE_URL") or "sqlite:///" + path.as_posix()
        if url.startswith("sqlite:"):
            path.parent.mkdir(parents=True, exist_ok=True)
        self.engine = create_engine(
            url,
            pool_pre_ping=True,
            connect_args={"timeout": 20} if url.startswith("sqlite:") else {},
        )
        if url.startswith("sqlite:"):
            with self.engine.connect() as c:
                c.exec_driver_sql("PRAGMA journal_mode=WAL")
        self.bus = None
        redis_url = os.getenv("AGENT_REDIS_URL")
        if redis_url:
            import redis

            self.bus = redis.Redis.from_url(
                redis_url, decode_responses=True, socket_timeout=3
            )

    def migrate(self):
        from . import scheduler

        M.create_all(self.engine)

    def one(self, table, key):
        with self.engine.connect() as c:
            r = c.execute(select(table).where(table.c.id == key)).mappings().first()
            return dict(r) if r else None

    def emit(self, c, root, task, role, event, worker=None, detail=None):
        c.execute(
            insert(events).values(
                id=uid(),
                root=root,
                task=task,
                role=role,
                event=event,
                worker=worker,
                at=time.time(),
                detail=dump(detail or {}),
            )
        )

    def publish(self, role, key=None):
        if self.bus is None:
            return
        from redis.exceptions import RedisError

        q = select(outbox).where(outbox.c.role == role, outbox.c.published == None)
        if key:
            q = q.where(outbox.c.id == key)
        with self.engine.connect() as c:
            rows = list(c.execute(q.limit(25)).mappings())
        for row in rows:
            try:
                self.bus.xadd(
                    "parkflow:agents:" + role,
                    decode(row["body"]),
                    maxlen=10000,
                    approximate=True,
                )
            except RedisError:
                return  # The next relay tick retries undelivered outbox entries.
            with self.engine.begin() as c:
                c.execute(
                    update(outbox)
                    .where(outbox.c.id == row["id"])
                    .values(published=time.time())
                )

    def receive(self, role, worker, body):
        e = Envelope.model_validate(body)
        entry = self.one(outbox, e.message_id)
        if not entry or decode(entry["body"]) != body or e.recipient != role:
            raise ValueError("Unbound notification")
        return self.claim(role, worker, e.task_id, e.message_id)

    def retry(self, t):
        if t["attempt"] >= 3:
            return False
        with self.engine.begin() as c:
            when = time.time() + 2 ** (t["attempt"] - 1)
            ok = c.execute(
                update(tasks)
                .where(
                    tasks.c.id == t["id"],
                    tasks.c.state == "RUNNING",
                    tasks.c.attempt == t["attempt"],
                    tasks.c.worker == t["worker"],
                    tasks.c.lease > time.time(),
                    tasks.c.deadline > when,
                )
                .values(lease=when, worker=None)
            ).rowcount
            if ok:
                self.emit(
                    c,
                    t["root"],
                    t["id"],
                    t["role"],
                    "RETRY_SCHEDULED",
                    detail={"attempt": t["attempt"]},
                )
            return ok == 1

    def submit(self, role, actor, payload, deadline, parent=None, root=None, key=None):
        key = key or uid()
        root = root or key
        if role not in REGISTRY or len(dump(payload)) > 50000:
            raise ValueError("Invalid task")
        parent_task = self.one(tasks, parent) if parent else None
        if parent and (
            not parent_task
            or parent_task["actor"] != actor
            or parent_task["root"] != root
            or parent_task["state"] != "RUNNING"
            or parent_task["lease"] <= time.time()
            or not (
                parent_task["role"] == "supervisor"
                and role != "supervisor"
                or parent_task["role"] == "recommendation"
                and role == "availability"
            )
            or not (
                key == stable(parent, role)
                # The Supervisor may delegate availability several times in one plan.
                or (parent_task["role"] == "supervisor" and role == "availability"
                    and key in {stable(parent, f"availability#{n}") for n in range(1, 9)})
            )
        ):
            raise ValueError("Unbound delegation")
        message = Envelope(
            message_id=key,
            task_id=key,
            parent_task_id=parent or "",
            correlation_id=root,
            causation_id=parent or payload.get("gateway_run_id") or root,
            sender=parent_task["role"] if parent else "gateway",
            recipient=role,
            timestamp=str(time.time()),
        )
        try:
            with self.engine.begin() as c:
                c.execute(
                    insert(tasks).values(
                        id=key,
                        root=root,
                        parent=parent,
                        role=role,
                        actor=actor,
                        payload=dump(payload),
                        state="QUEUED",
                        created=time.time(),
                        deadline=deadline,
                        lease=0,
                        attempt=0,
                    )
                )
                c.execute(
                    insert(outbox).values(
                        id=key, role=role, body=dump(message.model_dump())
                    )
                )
                self.emit(c, root, key, role, "TASK_CREATED", detail={"parent": parent})
        except IntegrityError:
            old = self.one(tasks, key)
            if not old or (old["root"], old["role"], old["actor"], old["payload"]) != (
                root,
                role,
                actor,
                dump(payload),
            ):
                raise
        self.publish(role, key)
        return key

    def claim(self, role, worker, key=None, message_id=None):
        now = time.time()
        with self.engine.begin() as c:
            # Expired tasks become terminal even if their worker died.
            c.execute(
                update(tasks)
                .where(
                    tasks.c.role == role,
                    tasks.c.deadline <= now,
                    tasks.c.state.in_(["QUEUED", "RUNNING"]),
                )
                .values(state="TIMED_OUT", error="DEADLINE")
            )
            c.execute(
                update(tasks)
                .where(
                    tasks.c.role == role,
                    tasks.c.state == "RUNNING",
                    tasks.c.lease < now,
                    tasks.c.attempt >= 3,
                )
                .values(state="FAILED", error="RETRY_LIMIT")
            )
            for failed in c.execute(
                select(tasks.c.id, tasks.c.error)
                .where(
                    tasks.c.role == role,
                    tasks.c.state.in_(["FAILED", "TIMED_OUT"]),
                    ~tasks.c.id.in_(select(dead.c.id)),
                )
                .limit(30)
            ):
                try:
                    with c.begin_nested():
                        c.execute(
                            insert(dead).values(
                                id=failed.id, role=role, at=now, reason=failed.error
                            )
                        )
                except IntegrityError:
                    pass
            eligible = and_(
                tasks.c.role == role,
                tasks.c.deadline > now,
                tasks.c.attempt < 3,
                or_(
                    tasks.c.state == "QUEUED",
                    and_(tasks.c.state == "RUNNING", tasks.c.lease < now),
                ),
            )
            if key is not None:
                eligible = and_(eligible, tasks.c.id == key)
            row = (
                c.execute(
                    select(tasks).where(eligible).order_by(tasks.c.created).limit(1)
                )
                .mappings()
                .first()
            )
            if not row:
                return None
            ok = c.execute(
                update(tasks)
                .where(tasks.c.id == row["id"], eligible)
                .values(
                    state="RUNNING",
                    worker=worker,
                    lease=now + 20,
                    attempt=tasks.c.attempt + 1,
                )
            ).rowcount
            if ok != 1:
                return None
            if message_id and not c.scalar(
                select(inbox.c.id).where(inbox.c.id == message_id)
            ):
                c.execute(
                    insert(inbox).values(
                        id=message_id, task=row["id"], accepted=now, worker=worker
                    )
                )
            self.emit(
                c,
                row["root"],
                row["id"],
                role,
                "TASK_ACCEPTED",
                worker,
                {"attempt": row["attempt"] + 1},
            )
            return dict(row, worker=worker, attempt=row["attempt"] + 1, state="RUNNING")

    def renew(self, t):
        with self.engine.begin() as c:
            return (
                c.execute(
                    update(tasks)
                    .where(
                        tasks.c.id == t["id"],
                        tasks.c.worker == t["worker"],
                        tasks.c.attempt == t["attempt"],
                        tasks.c.state == "RUNNING",
                        tasks.c.lease > time.time(),
                        tasks.c.deadline > time.time(),
                    )
                    .values(lease=time.time() + 20)
                ).rowcount
                == 1
            )

    def finish(self, t, result=None, error=None):
        with self.engine.begin() as c:
            state = "FAILED" if error else "SUCCEEDED"
            if c.execute(
                update(tasks)
                .where(
                    tasks.c.id == t["id"],
                    tasks.c.worker == t["worker"],
                    tasks.c.attempt == t["attempt"],
                    tasks.c.state == "RUNNING",
                    tasks.c.lease > time.time(),
                    tasks.c.deadline > time.time(),
                )
                .values(
                    state=state, result=dump(result) if not error else None, error=error
                )
            ).rowcount:
                self.emit(
                    c,
                    t["root"],
                    t["id"],
                    t["role"],
                    "TASK_" + state,
                    t["worker"],
                    {"error": error} if error else {},
                )

    def heartbeat(self, role, worker):
        with self.engine.begin() as c:
            if (
                c.execute(
                    update(workers)
                    .where(workers.c.id == worker)
                    .values(seen=time.time())
                ).rowcount
                == 0
            ):
                c.execute(
                    insert(workers).values(id=worker, role=role, seen=time.time())
                )

    def request(self, t, operation, payload):
        key = stable(t["id"], operation + dump(payload))
        try:
            with self.engine.begin() as c:
                if not c.scalar(
                    select(tasks.c.id).where(
                        tasks.c.id == t["id"],
                        tasks.c.state == "RUNNING",
                        tasks.c.worker == t["worker"],
                        tasks.c.attempt == t["attempt"],
                        tasks.c.lease > time.time(),
                        tasks.c.deadline > time.time(),
                    )
                ):
                    raise ValueError("Stale task")
                c.execute(
                    insert(tools).values(
                        id=key,
                        root=t["root"],
                        task=t["id"],
                        operation=operation,
                        payload=dump(payload),
                        state="QUEUED",
                    )
                )
                self.emit(
                    c,
                    t["root"],
                    t["id"],
                    t["role"],
                    "TOOL_REQUESTED",
                    t["worker"],
                    {"operation": operation},
                )
        except IntegrityError:
            pass
        return key

    def pending(self, root):
        with self.engine.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    select(tools).where(tools.c.root == root, tools.c.state == "QUEUED")
                ).mappings()
            ]

    def tool_result(self, r, result=None, error=None):
        with self.engine.begin() as c:
            c.execute(
                update(tools)
                .where(tools.c.id == r["id"], tools.c.state == "QUEUED")
                .values(
                    state="FAILED" if error else "SUCCEEDED",
                    result=dump(result) if not error else None,
                    error=error,
                )
            )
            self.emit(
                c,
                r["root"],
                r["task"],
                "executor",
                "TOOL_FAILED" if error else "TOOL_RESULT",
                detail={"operation": r["operation"], "error": error},
            )

    def trace(self, root):
        with self.engine.connect() as c:
            return [
                dict(r)
                for r in c.execute(
                    select(events).where(events.c.root == root).order_by(events.c.at)
                ).mappings()
            ]

    def overview(self):
        with self.engine.connect() as c:
            return {
                "dead_letters": [
                    dict(r)
                    for r in c.execute(
                        select(dead).order_by(dead.c.at.desc()).limit(30)
                    ).mappings()
                ],
                "workers": [
                    dict(r)
                    for r in c.execute(
                        select(workers).order_by(workers.c.seen.desc()).limit(100)
                    ).mappings()
                ],
                "tasks": [
                    dict(r)
                    for r in c.execute(
                        select(
                            tasks.c.id,
                            tasks.c.root,
                            tasks.c.parent,
                            tasks.c.role,
                            tasks.c.state,
                            tasks.c.worker,
                            tasks.c.attempt,
                            tasks.c.created,
                            tasks.c.error,
                        )
                        .order_by(tasks.c.created.desc())
                        .limit(100)
                    ).mappings()
                ],
            }

    def health_snapshot(self, *, freshness_seconds=15, now=None):
        """Return bounded, aggregate worker health for operator diagnostics.

        No task payloads, actor identifiers or tool arguments are included.
        """
        now = time.time() if now is None else float(now)
        with self.engine.connect() as c:
            worker_rows = [dict(row) for row in c.execute(
                select(workers.c.role, func.count().label("workers"),
                       func.max(workers.c.seen).label("last_seen"))
                .group_by(workers.c.role)
            ).mappings()]
            task_rows = [dict(row) for row in c.execute(
                select(tasks.c.role, tasks.c.state, func.count().label("count"))
                .group_by(tasks.c.role, tasks.c.state)
            ).mappings()]
            recent_task_rows = [dict(row) for row in c.execute(
                select(tasks.c.role, tasks.c.state, func.count().label("count"))
                .where(tasks.c.created >= now - 900)
                .group_by(tasks.c.role, tasks.c.state)
            ).mappings()]
            dead_count = c.execute(
                select(func.count()).select_from(dead).where(dead.c.at >= now - 900)
            ).scalar_one()
        worker_map = {}
        for row in worker_rows:
            seen = float(row["last_seen"] or 0)
            worker_map[row["role"]] = {
                "workers": int(row["workers"]),
                "last_seen": seen,
                "status": "ONLINE" if now - seen <= freshness_seconds else "STALE",
            }
        task_counts, recent_task_counts = {}, {}
        for row in task_rows:
            task_counts[row["state"]] = task_counts.get(row["state"], 0) + int(row["count"])
        for row in recent_task_rows:
            recent_task_counts[row["state"]] = recent_task_counts.get(row["state"], 0) + int(row["count"])
        return {
            "workers_by_role": worker_map,
            "tasks_by_state": task_counts,
            "tasks_by_state_15m": recent_task_counts,
            "tasks_by_role_state": task_rows,
            "recent_dead_letters_15m": int(dead_count or 0),
            "checked_at": now,
            "freshness_seconds": freshness_seconds,
        }

    def cancel(self, root):
        with self.engine.begin() as c:
            c.execute(
                update(tasks)
                .where(tasks.c.root == root, tasks.c.state.in_(["QUEUED", "RUNNING"]))
                .values(state="CANCELLED", error="GATEWAY_ENDED")
            )
            c.execute(
                update(tools)
                .where(tools.c.root == root, tools.c.state == "QUEUED")
                .values(state="FAILED", error="GATEWAY_ENDED")
            )

    def progress(self, actor, conversation_id):
        with self.engine.connect() as c:
            roots = c.execute(
                select(tasks)
                .where(tasks.c.actor == actor, tasks.c.role == "supervisor")
                .order_by(tasks.c.created.desc())
                .limit(30)
            ).mappings()
            root = next(
                (
                    r
                    for r in roots
                    if decode(r["payload"]).get("conversation_id") == conversation_id
                ),
                None,
            )
            if not root:
                return {"tasks": []}
            rows = c.execute(
                select(tasks.c.role, tasks.c.state, tasks.c.attempt)
                .where(tasks.c.root == root["id"])
                .order_by(tasks.c.created)
            ).mappings()
            return {
                "tasks": [dict(r) for r in rows],
                "root": root["id"],
                "started": root["created"],
            }
