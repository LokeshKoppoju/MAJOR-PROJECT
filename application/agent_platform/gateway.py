"""Gateway-owned broker. No worker can supply arbitrary arguments, URLs or writes.
Only the authenticated initiating gateway request can service its root's tools.
"""

import os, time
from fastapi import HTTPException
from .store import Store, tasks, decode, stable
from .contracts import SearchInput
from . import planning
from ..agent_handoffs import Handoff, check_read_evidence, DiscoveryBatch


def _error_label(error):
    """Keep the actionable failure code in the task journal, not just its class."""
    if isinstance(error, HTTPException):
        detail = str(error.detail).replace("\r", " ").replace("\n", " ").strip()
        return (f"HTTP_{error.status_code}:{detail}" if detail else f"HTTP_{error.status_code}")[:100]
    detail = str(error).replace("\r", " ").replace("\n", " ").strip()
    return (f"{type(error).__name__}:{detail}" if detail else type(error).__name__)[:100]


def enabled():
    return os.getenv("AGENT_PLATFORM_ENABLED", "false").strip().lower() == "true"


def orchestration_mode(environ=None) -> str:
    """Return the canonical orchestration mode used by Lara and worker services.

    PARKFLOW_ORCHESTRATOR is the public project setting.  The older
    AGENT_ORCHESTRATION flag remains a compatibility alias for deployments
    that have not migrated their environment file yet.
    """
    env = os.environ if environ is None else environ
    mode = str(env.get("PARKFLOW_ORCHESTRATOR", "")).strip().lower()
    if mode:
        if mode not in {"fixed", "adaptive"}:
            raise HTTPException(503, "PARKFLOW_ORCHESTRATOR must be fixed or adaptive")
        return "dynamic" if mode == "adaptive" else "fixed"
    legacy = str(env.get("AGENT_ORCHESTRATION", "fixed")).strip().lower()
    if legacy not in {"fixed", "dynamic"}:
        raise HTTPException(503, "AGENT_ORCHESTRATION must be fixed or dynamic")
    return legacy


def collaborate(
    user,
    run_id,
    task,
    prepare,
    recommend,
    *,
    store=None,
    timeout=None,
    conversation_id=None,
):
    store = store or Store()
    constraints = SearchInput.model_validate(task.arguments).model_dump(
        exclude_none=True
    )
    timeout = timeout or float(os.getenv("AGENT_WORKFLOW_TIMEOUT", "180"))
    if not 1 <= timeout <= 600:
        raise HTTPException(503, "Invalid agent workflow timeout")
    deadline = time.time() + timeout
    orchestration = orchestration_mode()
    root = store.submit(
        "supervisor",
        user["id"],
        {
            "constraints": constraints,
            "gateway_run_id": run_id,
            "conversation_id": conversation_id,
            "orchestration": orchestration,
        },
        deadline,
    )

    def execute(tool, args):
        handoff = Handoff.for_tool(tool, args, "read")
        result = prepare(user, tool, args, run_id=run_id)
        if result.get("status") != "EXECUTED" or result.get("tool") != tool:
            raise ValueError("Unverified result")
        check_read_evidence(handoff, result.get("result"))
        return result["result"]

    try:
        return _await(
            store, root, deadline, user, task, constraints, execute, recommend,
            orchestration == "dynamic",
        )
    finally:
        store.cancel(root)


def _await(store, root, deadline, user, task, constraints, execute, recommend, dynamic=False):
    found = None
    verified = {}
    unreachable = set()
    while time.time() < deadline:
        for request in store.pending(root):
            t = store.one(tasks, request["task"])
            operation = request["operation"]
            payload = decode(request["payload"])
            try:
                if (
                    not t
                    or t["root"] != root
                    or t["actor"] != user["id"]
                    or t["state"] != "RUNNING"
                    or t["lease"] < time.time()
                ):
                    raise ValueError("Invalid task identity")
                direct = t["parent"] == root and (
                    t["id"] == stable(root, t["role"])
                    or (dynamic and t["role"] == "availability"
                        and t["id"] in {stable(root, f"availability#{n}") for n in range(1, 9)})
                )
                recommendation_id = stable(root, "recommendation")
                delegated = (
                    t["role"] == "availability"
                    and t["parent"] == recommendation_id
                    and t["id"] == stable(recommendation_id, "availability")
                )
                if not (direct or delegated):
                    raise ValueError("Forbidden delegation")
                if delegated and (
                    not store.one(tasks, recommendation_id)
                    or store.one(tasks, recommendation_id)["state"] != "RUNNING"
                ):
                    raise ValueError("Delegation parent inactive")
                if operation == "search" and t["role"] == "search" and payload == {}:
                    found = DiscoveryBatch.from_executor(
                        execute(task.tool, task.arguments)
                    ).model_dump()
                    # Workers receive only compact allowlisted evidence (not raw URLs or credentials).
                    store.tool_result(
                        request,
                        {
                            "results": [
                                {"parking_id": r["parking_id"]}
                                for r in found["results"]
                            ]
                        },
                    )
                elif (
                    operation == "availability"
                    and t["role"] == "availability"
                    and found is not None
                    and set(payload) == {"parking_id"}
                ):
                    pid = payload["parking_id"]
                    row = next(
                        (r for r in found["results"] if r["parking_id"] == pid), None
                    )
                    if not row or (delegated and pid not in verified):
                        raise ValueError("Untrusted candidate")
                    args = {k: v for k, v in constraints.items() if k != "origin"}
                    args["parking_id"] = pid
                    name = (
                        "get_available_slots_filtered"
                        if "features" in args
                        else "get_available_slots"
                    )
                    try:
                        result = execute(name, args)
                    except Exception:
                        unreachable.add(pid)
                        raise
                    unreachable.discard(pid)
                    verified[pid] = len(result["slots"])
                    price = row.get("price_estimate") or {}
                    store.tool_result(
                        request,
                        {
                            "parking_id": pid,
                            "available_count": verified[pid],
                            "estimated_total_minor": price.get("estimated_total_minor"),
                            "distance_meters": row.get("distance_meters"),
                            "exploratory_occupancy_pct_30min": row.get("outlook", {})
                            .get("forecasts", {})
                            .get("occupancy", {})
                            .get("value"),
                            "analytical_wait_minutes": (
                                row.get("outlook", {}).get("queue") or {}
                            ).get("wait_minutes"),
                        },
                    )
                else:
                    raise ValueError("Forbidden operation")
            except Exception as exc:
                store.tool_result(request, error=_error_label(exc))
        state = store.one(tasks, root)
        if state and state["state"] == "SUCCEEDED":
            outcome = decode(state["result"])
            if isinstance(outcome, dict) and outcome.get("status") == "HANDOFF_REQUIRED":
                raise HTTPException(422, "I need one clarification before I can safely complete that request. Please confirm the location or the specific service you want me to inspect.")
            if not isinstance(outcome, dict) or not isinstance(outcome.get("ids"), list):
                raise HTTPException(502, "The assistant returned an incomplete discovery result. No reservation was changed.")
            ids = outcome["ids"]
            available = {pid for pid, count in verified.items() if count > 0}
            every = {r["parking_id"] for r in found["results"]} if found else set()
            # The gateway judges completeness from its own record of what it executed.
            if dynamic:
                skipped = every - set(verified) - unreachable
                incomplete = (skipped and len(available) < planning.ENOUGH) or (unreachable and not available)
            else:
                incomplete = set(verified) != every
            if (
                found is None
                or incomplete
                or len(ids) != len(set(ids))
                or not set(ids) <= available
                or (dynamic and available and not ids and outcome.get("ranking") != "recommendation")
            ):
                raise HTTPException(502, "Agent result failed evidence validation")
            ranked = recommend(
                found,
                constraints["vehicle_type"],
                15,
                constraints.get("features", "").split(",")
                if constraints.get("features")
                else [],
            )
            lookup = {r["parking_id"]: r for r in ranked["results"]}
            ranked["results"] = [lookup[pid] for pid in ids if pid in lookup]
            if dynamic:
                ranked["orchestration"] = {
                    "ranking": outcome.get("ranking"),
                    "unverified_facilities": sorted(every - set(verified)),
                }
                if unreachable:  # Lara already tells the customer about this warning
                    ranked["warnings"] = [*ranked.get("warnings", []), "PMS_VERIFICATION_INCOMPLETE"]
            return {
                "status": "EXECUTED",
                "tool": task.tool,
                "result": ranked,
                "distributed_root": root,
            }
        if state and state["state"] in {"FAILED", "TIMED_OUT", "CANCELLED"}:
            break
        time.sleep(0.15)
    raise HTTPException(
        503,
        "Distributed discovery unavailable; manual parking remains available. No reservation was changed.",
    )


def specialist(user, run_id, operation, execute, conversation_id=None, *, store=None):
    """Delegate one authorized read/preview. Evidence and consent stay in this request."""
    from .contracts import ServiceGoal, GOALS

    role, allowed = GOALS[operation]
    required = "operator" if role == "monitoring" else "customer"
    if user.get("role") != required:
        raise HTTPException(403, "Wrong specialist scope")
    goal = ServiceGoal(
        operation=operation, gateway_run_id=run_id, conversation_id=conversation_id
    )
    store = store or Store()
    deadline = time.time() + min(
        180, max(1, float(os.getenv("AGENT_WORKFLOW_TIMEOUT", "90")))
    )
    root = store.submit("supervisor", user["id"], goal.model_dump(), deadline)
    child = stable(root, role)
    result = None
    try:
        while time.time() < deadline:
            for request in store.pending(root):
                t = store.one(tasks, child)
                if (
                    not t
                    or t["root"] != root
                    or t["parent"] != root
                    or t["actor"] != user["id"]
                    or t["role"] != role
                    or t["state"] != "RUNNING"
                    or t["lease"] <= time.time()
                    or request["task"] != child
                    or request["operation"] != allowed
                    or decode(request["payload"]) != {}
                    or result is not None
                ):
                    store.tool_result(request, error="DENIED")
                    raise HTTPException(403, "Unbound request denied")
                try:
                    result = execute()
                    preview = operation in {
                        "create_hold",
                        "cancel_booking",
                        "confirm_booking",
                    }
                    if preview and (
                        result.get("status") != "AWAITING_CONFIRMATION"
                        or not result.get("receipt")
                    ):
                        raise HTTPException(502, "Missing protected preview")
                    store.tool_result(
                        request,
                        {
                            "outcome": "WAITING_FOR_APPROVAL"
                            if preview
                            else "READ_COMPLETE"
                        },
                    )
                except Exception as exc:
                    store.tool_result(request, error=_error_label(exc))
                    raise
            state = store.one(tasks, root)
            if state["state"] == "SUCCEEDED":
                completed = decode(state["result"])
                if isinstance(completed, dict) and completed.get("status") == "HANDOFF_REQUIRED":
                    raise HTTPException(422, "I need one clarification before I can safely complete that request. Please confirm the booking, facility, or service you want me to inspect.")
                if result is None or not isinstance(completed, dict) or completed.get("action") != allowed:
                    break
                with store.engine.begin() as c:
                    store.emit(
                        c,
                        root,
                        child,
                        role,
                        "AWAITING_CONFIRMATION"
                        if result.get("receipt")
                        else "READ_COMPLETE",
                        detail={"gateway_run_id": run_id},
                    )
                return result
            if state["state"] in {"FAILED", "TIMED_OUT", "CANCELLED"}:
                break
            time.sleep(0.1)
        raise HTTPException(
            503,
            "Assistant review unavailable. Use the manual workflow. Nothing was confirmed.",
        )
    finally:
        store.cancel(root)
