"""Safety-constrained adaptive Supervisor.

The plan is not a stored sequence. After every step the Supervisor derives what
is still needed from the request and the evidence held, so completed work is
kept when something fails or the customer changes a requirement. Independent
availability checks run in parallel. A model may choose between legal recovery
options; it can never add an operation, write, or bypass approval.
"""
from __future__ import annotations

import time
import contextvars
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import replace

from .agents import (AvailabilityAgent, BookingAgent, DiscoveryAgent, LocationAgent,
                     RecommendationAgent)
from .contracts import Budget, Features, TaskRequest, ToolError
from .task_graph import application_lifecycle, deterministic_plan, validate_task_graph

# Which held results a changed requirement makes stale.
INVALIDATES = {
    "destination": ("location", "candidates", "checks"),
    "facility_id": ("candidates", "checks"),
    "vehicle_type": ("candidates", "checks"),
    "features": ("candidates", "checks"),
    "start_time": ("checks",),
    "end_time": ("checks",),
    "budget_minor": (),
    "preferred_price_min_minor": (),
    "preferred_price_max_minor": (),
    "max_distance_meters": (),
    "preferred_features": (),
    "preference": (),
    "intent": (),
}


def default_choice(options, _observation):
    return options[0]


class Supervisor:
    def __init__(self, tools, request: TaskRequest, *, budget=None, features=None,
                 choose=default_choice, graph_planner=None):
        self.tools, self.request = tools, request
        self.budget, self.features = budget or Budget(), features or Features()
        self.choose, self.graph_planner = choose, graph_planner
        if graph_planner is not None:
            self.graph = graph_planner(request)
        else:
            self.graph = validate_task_graph(
                deterministic_plan(request.intent, bool(request.facility_id),
                                   include_verification=request.intent.startswith("book")),
                intent=request.intent, facility_known=bool(request.facility_id),
                planner_mode="deterministic_test")
        self.location_agent, self.discovery = LocationAgent(), DiscoveryAgent()
        self.availability, self.recommender = AvailabilityAgent(), RecommendationAgent()
        self.booking = BookingAgent()
        self.trace, self.counts = [], {"tool_calls": 0, "agent_calls": 0, "retries": 0,
                                       "model_calls": 1 if self.graph.planner_mode == "gemma" else 0,
                                       "replans": 0}
        self.location = self.candidates = None
        self.checks, self.excluded = {}, {}
        self.widened = False
        self.note("task_graph_accepted", planner_mode=self.graph.planner_mode,
                  graph=self.graph.as_dict())

    # -- infrastructure -------------------------------------------------------
    def note(self, event, **detail):
        self.trace.append({"at": round(time.monotonic(), 4), "event": event, **detail})

    def _decide(self, options, observation):
        if len(options) == 1 or self.counts["model_calls"] >= self.budget.max_model_calls:
            return options[0]
        if self.choose is not default_choice:
            self.counts["model_calls"] += 1
        chosen = self.choose(options, observation)
        chosen = chosen if chosen in options else options[0]  # never an unlisted action
        self.note("decision", options=options, chosen=chosen)
        return chosen

    def _within_budget(self, started):
        return (self.counts["tool_calls"] < self.budget.max_tool_calls
                and time.monotonic() - started < self.budget.max_seconds)

    def _run(self, jobs, parallel):
        """jobs: [(key, agent, function, args)] -> {key: AgentResult}"""
        def guarded(call):
            def bounded(*args):
                pool = ThreadPoolExecutor(max_workers=1)
                try:
                    context = contextvars.copy_context()
                    return pool.submit(context.run, call, *args).result(timeout=self.budget.step_timeout)
                except FutureTimeout:
                    raise ToolError(ToolError.TRANSIENT, "step timed out")
                finally:
                    pool.shutdown(wait=False)
            return bounded

        self.counts["tool_calls"] += len(jobs)
        self.counts["agent_calls"] += len(jobs)
        if parallel and len(jobs) > 1:
            with ThreadPoolExecutor(max_workers=self.budget.max_parallel) as pool:
                futures = {key: pool.submit(contextvars.copy_context().run, agent.run, guarded(call), *args)
                           for key, agent, call, args in jobs}
                results = {key: future.result() for key, future in futures.items()}
        else:
            results = {key: agent.run(guarded(call), *args) for key, agent, call, args in jobs}
        for key, item in results.items():
            self.note("agent_result", agent=item.agent_id, task=item.task_id, target=key,
                      status=item.status, error=item.error)
        return results

    def _step(self, agent, call, *args):
        """One read step with bounded, classified retry."""
        result = None
        for attempt in range(1, self.budget.max_attempts + 1):
            result = self._run([(agent.name, agent, call, args)], False)[agent.name]
            if result.status == "OK" or not self._may_retry(result, attempt):
                break
        return result

    def _may_retry(self, result, attempt):
        if not (self.features.recovery and result.error["class"] == ToolError.TRANSIENT
                and attempt < self.budget.max_attempts):
            return False
        if self._decide(["retry", "skip"], {"error": result.error, "agent": result.agent_id}) != "retry":
            return False
        self.counts["retries"] += 1
        return True

    # -- evidence -------------------------------------------------------------
    def valid_availability(self, pid, value):
        if not self.features.validation:
            return True
        return (isinstance(value, dict) and value.get("parking_id") == pid and value.get("source") == "pms"
                and isinstance(value.get("slots"), list)
                and all(isinstance(code, str) and code for code in value["slots"])
                and time.time() - value.get("observed_at", 0) < 60)

    # -- planning -------------------------------------------------------------
    def update(self, **changes):
        """Apply a requirement change and drop only the results it makes stale."""
        changed = [k for k, v in changes.items() if getattr(self.request, k) != v]
        self.request = replace(self.request, **changes)
        if changed and self.graph_planner is not None:
            # A changed customer requirement invalidates the old model plan too.
            self.graph = self.graph_planner(self.request)
            self.note("task_graph_replanned", planner_mode=self.graph.planner_mode,
                      graph=self.graph.as_dict())
        stale = {name for key in changed for name in INVALIDATES[key]}
        if "location" in stale:
            self.location = None
        if "candidates" in stale:
            self.candidates, self.excluded = None, {}
        if "checks" in stale:
            self.checks, self.excluded = {}, {}
        self.note("requirements_changed", fields=changed, invalidated=sorted(stale))

    def _discover(self, radius_km):
        request = self.request
        if request.facility_id:
            found = self._step(self.discovery, self.tools.facility, request.facility_id)
            return found, ([found.result] if found.status == "OK" else [])
        if request.destination and self.location is None:
            located = self._step(self.location_agent, self.tools.locate, request.destination)
            if located.status != "OK":
                return located, []
            self.location = located.result
        found = self._step(self.discovery, self.tools.search, request, self.location, radius_km)
        return found, (found.result if found.status == "OK" else [])

    def _check(self, started):
        """Verify every candidate still lacking evidence, retrying within limits."""
        attempts = {}
        while self._within_budget(started):
            pending = [pid for pid in self.candidates if pid not in self.checks and pid not in self.excluded]
            if not pending:
                return True
            pending = pending[: min(self.graph.fanout,
                                     self.budget.max_tool_calls - self.counts["tool_calls"])]
            jobs = [(pid, self.availability, self.tools.availability, (pid, self.request)) for pid in pending]
            for pid, result in self._run(jobs, self.features.parallel and self.graph.fanout > 1).items():
                attempts[pid] = attempts.get(pid, 0) + 1
                if result.status == "OK" and self.valid_availability(pid, result.result):
                    self.checks[pid] = result
                    continue
                if result.status == "OK":
                    result = self.availability.run(_reject)
                    self.note("evidence_rejected", target=pid)
                if self._may_retry(result, attempts[pid]):
                    continue
                if not self.features.replanning:
                    return False  # without replanning, one lost dependency ends the plan
                self.excluded[pid] = result.error["class"]
                self.counts["replans"] += 1
                self.note("replan", reason="facility_excluded", target=pid)
        return False

    def plan_and_execute(self):
        """Bring the evidence up to date for the current request and report it."""
        started = time.monotonic()
        radius = 15.0
        while self._within_budget(started):
            if self.candidates is None:
                found, rows = self._discover(radius)
                if found.status != "OK":
                    return self._outcome("FAILED", reason=found.error["class"])
                self.candidates = {row["parking_id"]: row for row in rows}
                self.note("planned", steps=[f"availability:{pid}" for pid in self.candidates])
            if not self._check(started):
                return self._outcome("FAILED", reason="INCOMPLETE_VERIFICATION")
            rows = [{**self.candidates[pid], **check.result} for pid, check in self.checks.items()
                    if check.result.get("slots")]
            if rows:
                break
            # Nothing usable. Widening is a new discovery, attempted once and disclosed.
            can_widen = (self.features.replanning and not self.widened and not self.request.facility_id
                         and not self.excluded)
            if can_widen and self._decide(["widen", "stop"], {"checked": len(self.checks)}) == "widen":
                self.widened, self.candidates, radius = True, None, 30.0
                self.counts["replans"] += 1
                self.note("replan", reason="widen_search")
                continue
            break
        else:
            return self._outcome("FAILED", reason="BUDGET_EXHAUSTED")

        if self.excluded and not self.checks:
            return self._outcome("FAILED", reason="NOTHING_VERIFIED")
        if not rows:
            return self._outcome("NO_AVAILABILITY")
        if self.request.facility_id:
            # This is an explicit user-selected facility, already obtained from
            # the filtered discovery result. Do not discard it because its
            # discovery-only price/distance fields are absent here; the final
            # PMS quote is checked against the hard budget before a hold preview.
            ranking = [self.request.facility_id] if any(
                row.get("parking_id") == self.request.facility_id for row in rows) else []
        elif len(rows) == 1 and self.request.budget_minor is None and self.request.max_distance_meters is None:
            ranking = [rows[0]["parking_id"]]  # nothing to rank
        else:
            self.counts["agent_calls"] += 1
            ranking = self.recommender.rank(self.request, rows).result
        if not ranking:
            return self._outcome("NO_AVAILABILITY", reason="OVER_BUDGET")
        return self._outcome("OK", ranking=ranking)

    def _outcome(self, status, **extra):
        return {"status": status, "ranking": [], "widened_search": self.widened,
                "task_graph": self.graph.as_dict(),
                "lifecycle": application_lifecycle(self.graph),
                "unverified": sorted(self.excluded),
                "availability": {pid: check.result for pid, check in self.checks.items()},
                **extra}

    # -- consequential operations --------------------------------------------
    def propose_hold(self):
        """Plan, then prepare a proposal for the customer to approve."""
        outcome = self.plan_and_execute()
        if outcome["status"] != "OK":
            return outcome
        pid = outcome["ranking"][0]
        available_slots = outcome["availability"][pid]["slots"]
        # The model can request a final verification node, but cannot write.
        # This is a fresh read immediately before creating the signed proposal;
        # prepare_hold then performs its own authoritative availability check.
        if "verification" in self.graph.order:
            verified = self._step(self.availability, self.tools.availability, pid, self.request)
            if (verified.status != "OK" or not self.valid_availability(pid, verified.result)
                    or not self.request.slot_code and not verified.result.get("slots")
                    or self.request.slot_code and self.request.slot_code not in verified.result.get("slots", [])):
                self.note("final_verification_failed", target=pid, status=verified.status)
                return {**outcome, "status": "NO_AVAILABILITY", "reason": "FINAL_VERIFICATION_FAILED"}
            self.checks[pid] = verified
            available_slots = verified.result["slots"]
            self.note("final_verification_passed", target=pid, slot_count=len(available_slots))
        slot = (self.request.slot_code if self.request.slot_code in available_slots
                else available_slots[0] if self.request.slot_code is None and available_slots else None)
        if slot is None:
            return {**outcome, "status": "NO_AVAILABILITY", "reason": "SELECTED_SLOT_UNAVAILABLE"}
        preview = self._step(self.booking, self.tools.prepare_hold, pid, slot, self.request)
        if preview.status != "OK":
            return {**outcome, "status": "FAILED", "reason": preview.error["class"]}
        return {**outcome, "status": "AWAITING_APPROVAL", "proposal": preview.result,
                "customer_action": "APPROVAL_REQUIRED"}

    def after_commit_failure(self, proposal, error: ToolError):
        """Decide what follows a failed, customer-approved write. Never repeats it."""
        if error.kind == ToolError.UNCERTAIN and self.features.recovery:
            status = self._step(self.booking, self.tools.verify, proposal)
            self.note("verified_uncertain_write", status=status.status)
            if status.status == "OK" and status.result:
                return {"status": "VERIFIED", "record": status.result}
            return {"status": "UNCERTAIN"}
        if error.kind == ToolError.CONFLICT and self.features.replanning:
            pid = proposal["parking_id"]
            self.checks.pop(pid, None)  # only this facility's evidence is stale
            self.counts["replans"] += 1
            self.note("replan", reason="conflict", target=pid)
            return self.propose_hold()  # a new proposal needs a new approval
        return {"status": "FAILED", "reason": error.kind}


def _reject():
    raise ToolError(ToolError.TRANSIENT, "evidence failed validation")
