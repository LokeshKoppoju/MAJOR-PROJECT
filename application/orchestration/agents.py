"""Specialists. Each owns one responsibility and returns evidence, not prose.

They are deterministic executors. Planning decisions belong to the Supervisor.
"""
from __future__ import annotations

from .contracts import AgentResult, ToolError, new_id


class Agent:
    name = "agent"
    source = "executor"

    def run(self, call, *args):
        task_id = new_id()
        try:
            value = call(*args)
        except ToolError as error:
            return AgentResult(task_id, self.name, "FAILED", error={"class": error.kind, "message": str(error)})
        return AgentResult(task_id, self.name, "OK", value,
                           evidence={"source": self.source, "reference": task_id})


class LocationAgent(Agent):
    name, source = "location", "location_resolver"


class DiscoveryAgent(Agent):
    name, source = "discovery", "network_directory"


class AvailabilityAgent(Agent):
    name, source = "availability", "pms"


class BookingAgent(Agent):
    """Prepares a proposal. It has no way to commit one."""

    name, source = "booking", "pms_preview"


class RecommendationAgent(Agent):
    name, source = "recommendation", "verified_evidence"

    def rank(self, request, rows):
        def key(row):
            price = row.get("price_minor")
            distance = row.get("distance_meters")
            price = float("inf") if price is None else price
            distance = float("inf") if distance is None else distance
            if request.preference == "cheapest":
                primary, secondary = price, distance
            elif request.preference == "balanced":
                primary, secondary = distance + price / 1000, distance
            else:
                primary, secondary = distance, price
            offered = {x.get("code") for x in row.get("features", []) if isinstance(x, dict)
                       and x.get("support_status") == "SUPPORTED"
                       and x.get("operational_status") == "AVAILABLE"}
            missing_soft = len(set(request.preferred_features) - offered)
            preferred_range_penalty = 0
            if request.preferred_price_min_minor is not None and price != float("inf"):
                if price < request.preferred_price_min_minor:
                    preferred_range_penalty = request.preferred_price_min_minor - price
            if request.preferred_price_max_minor is not None and price != float("inf"):
                if price > request.preferred_price_max_minor:
                    preferred_range_penalty = price - request.preferred_price_max_minor
            return (missing_soft, preferred_range_penalty, primary, secondary, row["parking_id"])

        eligible = [r for r in rows if request.budget_minor is None
                    or (type(r.get("price_minor")) is int and r["price_minor"] <= request.budget_minor)]
        eligible = [r for r in eligible if request.max_distance_meters is None
                    or (type(r.get("distance_meters")) is int
                        and r["distance_meters"] <= request.max_distance_meters)]
        return self.run(lambda: [r["parking_id"] for r in sorted(eligible, key=key)])
