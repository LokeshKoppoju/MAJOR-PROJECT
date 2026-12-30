"""Shared, safety-constrained task-graph contract for production and research.

A planner may reorder independent work, choose a bounded discovery width and
request a verification step. It cannot invent tools, remove mandatory checks,
add a consequential action, or bypass customer approval/Trusted Executor.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

ALLOWED_AGENTS = frozenset({
    "location", "discovery", "availability", "recommendation",
    "verification", "booking", "payment",
})
DEPENDENCIES = {
    "location": (),
    "discovery": (),
    "availability": ("source",),
    "recommendation": ("availability",),
    "verification": ("recommendation",),
    "booking": ("recommendation",),
    "payment": ("booking",),
}


@dataclass(frozen=True)
class TaskNode:
    agent: str
    after: tuple[str, ...] = ()


@dataclass(frozen=True)
class TaskGraph:
    order: tuple[str, ...]
    source: str
    fanout: int
    tasks: tuple[TaskNode, ...]
    planner_mode: str

    def as_dict(self):
        return {
            "order": list(self.order),
            "source": self.source,
            "fanout": self.fanout,
            "tasks": [{"agent": node.agent, "after": list(node.after)} for node in self.tasks],
            "planner_mode": self.planner_mode,
        }


def validate_task_graph(plan: dict, *, intent: str, facility_known: bool,
                        planner_mode: str = "model") -> TaskGraph:
    """Validate model-produced or deterministic plans against the same contract.

    The validator is shared by Lara's application Supervisor and the HTTP
    research harness. Invalid plans fail closed; callers decide how to surface
    a planner error, never silently execute arbitrary tool names.
    """
    if not isinstance(plan, dict) or not isinstance(plan.get("tasks"), list):
        raise ValueError("planner returned an invalid task list")
    tasks: dict[str, set[str]] = {}
    normalized = []
    for item in plan["tasks"]:
        if not isinstance(item, dict):
            raise ValueError("planner returned a malformed task")
        agent = item.get("agent")
        after = item.get("after") or []
        if agent not in ALLOWED_AGENTS or agent in tasks or not isinstance(after, list):
            raise ValueError("planner returned an unknown, repeated or malformed agent")
        if any(not isinstance(dep, str) for dep in after):
            raise ValueError("planner returned invalid task dependencies")
        tasks[agent] = set(after)
        normalized.append(TaskNode(agent, tuple(after)))

    source = plan.get("source", "search")
    fanout = plan.get("fanout", 3)
    if source not in {"search", "list_facilities"} or type(fanout) is not int:
        raise ValueError("planner returned an invalid strategy")
    if intent not in {"discover", "compare", "book", "book_and_pay"}:
        raise ValueError("unsupported planning intent")
    finder = "location" if facility_known else "discovery"
    required = {finder, "availability", "recommendation"}
    if intent.startswith("book"):
        required.add("booking")
    if intent == "book_and_pay":
        required.add("payment")
    if not required <= set(tasks) or set(tasks) - required - {"verification"}:
        raise ValueError("plan does not match customer intent")

    order: list[str] = []
    while len(order) < len(tasks):
        ready = [agent for agent, deps in tasks.items()
                 if agent not in order and deps <= set(order)]
        if not ready:
            raise ValueError("task graph has a cycle or missing dependency")
        order.extend(sorted(ready))

    def ancestors(agent: str, visited: set[str] | None = None) -> set[str]:
        visited = set() if visited is None else visited
        if agent in visited:
            return set()
        visited.add(agent)
        direct = tasks[agent]
        result = set(direct)
        for dep in direct:
            if dep in tasks:
                result.update(ancestors(dep, visited))
        return result

    for agent in tasks:
        required_ancestors = {finder if dep == "source" else dep for dep in DEPENDENCIES[agent]}
        if agent == "booking" and "verification" in tasks:
            required_ancestors.add("verification")
        if not required_ancestors <= ancestors(agent):
            raise ValueError(f"{agent} is planned before required evidence")

    return TaskGraph(tuple(order), source, max(1, min(8, fanout)), tuple(normalized), planner_mode)


def deterministic_plan(intent: str, facility_known: bool, *, fanout: int = 3,
                       include_verification: bool = False) -> dict:
    finder = "location" if facility_known else "discovery"
    tasks = [{"agent": finder, "after": []},
             {"agent": "availability", "after": [finder]},
             {"agent": "recommendation", "after": ["availability"]}]
    if include_verification:
        tasks.append({"agent": "verification", "after": ["recommendation"]})
    if intent.startswith("book"):
        tasks.append({"agent": "booking", "after": ["verification" if include_verification else "recommendation"]})
    if intent == "book_and_pay":
        tasks.append({"agent": "payment", "after": ["booking"]})
    return {"tasks": tasks, "source": "search", "fanout": fanout}


def application_lifecycle(graph: TaskGraph) -> dict:
    """Expose the remaining customer/commit/payment/access gates explicitly."""
    nodes = [{"agent": n.agent, "after": list(n.after), "status": "SUPERVISED"} for n in graph.tasks]
    if "booking" in graph.order:
        nodes.extend([
            {"agent": "customer_approval", "after": ["booking"], "status": "REQUIRED_GATE"},
            {"agent": "trusted_commit", "after": ["customer_approval"], "status": "BLOCKED_UNTIL_APPROVAL"},
            {"agent": "payment_verification", "after": ["trusted_commit"], "status": "BLOCKED_UNTIL_COMMIT"},
            {"agent": "qr_issuance", "after": ["payment_verification"], "status": "BLOCKED_UNTIL_PAYMENT_SUCCESS"},
        ])
    return {"nodes": nodes, "model_cannot_authorize_writes": True,
            "customer_approval_required": "booking" in graph.order,
            "writes_via_trusted_executor_only": True}
