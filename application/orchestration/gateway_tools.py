"""Run the adaptive Supervisor through the gateway's authorised read tools."""
from __future__ import annotations

import time
from decimal import Decimal, InvalidOperation

from fastapi import HTTPException

from .contracts import TaskRequest, ToolError
from .model import chooser
from .supervisor import Supervisor


def _classify(error: HTTPException):
    if error.status_code in {403, 404, 409}:
        return ToolError(ToolError.UNAVAILABLE, str(error.detail))
    return ToolError(ToolError.TRANSIENT, str(error.detail))


class GatewayTools:
    def __init__(self, user, run_id, task, prepare):
        self.user, self.run_id, self.task, self.prepare = user, run_id, task, prepare
        self.found = None

    def _execute(self, tool, args):
        try:
            outcome = self.prepare(self.user, tool, args, run_id=self.run_id)
        except HTTPException as error:
            raise _classify(error)
        if outcome.get("status") != "EXECUTED" or outcome.get("tool") != tool:
            raise ToolError(ToolError.UNAVAILABLE, "unverified result")
        return outcome["result"]

    def search(self, request, _location, _radius):
        self.found = self._execute(self.task.tool, dict(self.task.arguments))
        return [{**row, "price_minor": (row.get("price_estimate") or {}).get("estimated_total_minor")}
                for row in self.found["results"]]

    def availability(self, pid, request):
        args = {k: v for k, v in self.task.arguments.items() if k != "origin"}
        args["parking_id"] = pid
        tool = "get_available_slots_filtered" if "features" in args else "get_available_slots"
        slots = self._execute(tool, args)["slots"]
        return {"parking_id": pid, "source": "pms", "observed_at": time.time(),
                "slots": [slot["slot_code"] for slot in slots]}


def adaptive_discovery(user, run_id, task, prepare, recommend, context=None):
    context = context or {}
    args = dict(task.arguments)
    features = tuple(filter(None, args.get("features", "").split(",")))
    tools = GatewayTools(user, run_id, task, prepare)
    # The search tool already holds the destination, so no separate location step.
    request = TaskRequest(
        intent="discover", destination=None,
        vehicle_type=args.get("vehicle_type", "CAR"), features=features,
        preferred_features=tuple(x for x in context.get("preferred_features", []) if isinstance(x, str)),
        budget_minor=context.get("max_budget_minor"),
        preferred_price_min_minor=context.get("preferred_price_min_minor"),
        preferred_price_max_minor=context.get("preferred_price_max_minor"),
        max_distance_meters=context.get("max_distance_meters"),
        preference=context.get("price_preference") or "balanced",
        start_time=args.get("start_time", ""), end_time=args.get("end_time", ""))
    from .model import task_planner
    supervisor = Supervisor(tools, request, choose=chooser(), graph_planner=task_planner())
    supervisor.widened = True  # the gateway search has no radius argument to widen
    outcome = supervisor.plan_and_execute()
    if outcome["status"] == "FAILED":
        raise HTTPException(503, "Availability could not be verified. No reservation was changed.")
    available = {pid for pid, check in outcome["availability"].items() if check["slots"]}
    data = {**tools.found, "results": [r for r in tools.found["results"] if r["parking_id"] in available]}
    ranked = recommend(
        data, args["vehicle_type"], 15, list(features), request.budget_minor,
        request.max_distance_meters, list(request.preferred_features),
        request.preferred_price_min_minor, request.preferred_price_max_minor,
        request.preference)
    ranked["orchestration"] = {"engine": "adaptive", "unverified_facilities": outcome["unverified"],
                               "counts": supervisor.counts, "task_graph": outcome.get("task_graph"),
                               "lifecycle": outcome.get("lifecycle"),
                               "planner_mode": supervisor.graph.planner_mode}
    if outcome["unverified"]:
        ranked["warnings"] = [*ranked.get("warnings", []), "PMS_VERIFICATION_INCOMPLETE"]
    return {"status": "EXECUTED", "tool": task.tool, "result": ranked}


class GatewayBookingTools(GatewayTools):
    """Booking proposal adapter. It can prepare an approval receipt, never commit."""

    def __init__(self, user, run_id, task, prepare, request):
        super().__init__(user, run_id, task, prepare)
        self.request = request
        self.slot_rows = {}

    def facility(self, parking_id):
        result = self._execute("get_facility", {"parking_id": parking_id})
        if result.get("parking_id") != parking_id:
            raise ToolError(ToolError.UNAVAILABLE, "Facility identity did not match the selected facility")
        # A facility was already selected from a filtered Network result. The
        # final price and eligibility are rechecked against PMS below.
        return {**result, "distance_meters": 0, "price_minor": None}

    def availability(self, parking_id, request):
        args = {
            "parking_id": parking_id,
            "start_time": request.start_time,
            "end_time": request.end_time,
            "vehicle_type": request.vehicle_type,
        }
        if request.features:
            args["features"] = ",".join(request.features)
            tool = "get_available_slots_filtered"
        else:
            tool = "get_available_slots"
        result = self._execute(tool, args)
        rows = result.get("slots", [])
        self.slot_rows[parking_id] = {row.get("slot_code"): row for row in rows if isinstance(row, dict)}
        return {
            "parking_id": parking_id,
            "source": "pms",
            "observed_at": time.time(),
            "slots": [row["slot_code"] for row in rows if isinstance(row, dict) and isinstance(row.get("slot_code"), str)],
        }

    def prepare_hold(self, parking_id, slot_code, request):
        row = self.slot_rows.get(parking_id, {}).get(slot_code)
        if row is None:
            raise ToolError(ToolError.CONFLICT, "The selected slot is no longer in the verified PMS result")
        if request.budget_minor is not None:
            try:
                amount_minor = int((Decimal(str(row["estimated_amount"])) * 100).quantize(Decimal("1")))
            except (KeyError, InvalidOperation, ValueError, TypeError):
                raise ToolError(ToolError.UNAVAILABLE, "PMS did not provide a verifiable price for the budget limit") from None
            if amount_minor > request.budget_minor:
                raise ToolError(ToolError.UNAVAILABLE, "The current PMS quote exceeds the customer's maximum budget")
        args = {
            "parking_id": parking_id,
            "slot_code": slot_code,
            "start_time": request.start_time,
            "end_time": request.end_time,
            "vehicle_id": request.vehicle_id,
        }
        def trusted_preview():
            # This server-owned callback is the only path to the Safety receipt.
            # The specialist can review/handoff but cannot call the PMS write itself.
            return self.prepare(
                self.user, "create_hold", args,
                required_features=list(request.features), run_id=self.run_id,
                max_budget_minor=request.budget_minor,
            )
        try:
            from application.agent_platform.gateway import enabled, orchestration_mode, specialist
            if enabled() and orchestration_mode() == "dynamic":
                outcome = specialist(self.user, self.run_id, "create_hold", trusted_preview,
                                     conversation_id=getattr(request, "conversation_id", None))
            else:
                outcome = trusted_preview()
        except HTTPException as error:
            if error.status_code == 409:
                raise ToolError(ToolError.CONFLICT, str(error.detail)) from None
            raise _classify(error) from None
        if outcome.get("status") != "AWAITING_CONFIRMATION" or outcome.get("tool") != "create_hold":
            raise ToolError(ToolError.UNAVAILABLE, "Booking proposal was not approved by the trusted executor")
        return {
            "receipt": outcome["receipt"],
            "preview": outcome["preview"],
            "expires_in_seconds": outcome.get("expires_in_seconds"),
            "tool": "create_hold",
            "status": outcome["status"],
        }

    def verify(self, _proposal):
        # Never infer the outcome of a write from an untrusted local state.
        # The customer-facing confirmation endpoint performs authoritative lookup.
        raise ToolError(ToolError.UNCERTAIN, "Use the authenticated booking status endpoint to verify an uncertain commit")


def adaptive_booking_proposal(user, run_id, prepare, request):
    """Use the adaptive Supervisor to prepare a customer-approved hold proposal."""
    from .contracts import TaskRequest
    tools = GatewayBookingTools(user, run_id, None, prepare, request)
    from .model import task_planner
    supervisor = Supervisor(tools, request, choose=chooser(), graph_planner=task_planner())
    outcome = supervisor.propose_hold()
    outcome["orchestration"] = {"engine": "adaptive", "counts": supervisor.counts,
                                 "trace": supervisor.trace, "task_graph": outcome.get("task_graph"),
                                 "lifecycle": outcome.get("lifecycle"),
                                 "planner_mode": supervisor.graph.planner_mode}
    return outcome
