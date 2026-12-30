"""Matched static control: fixed ordering plus the same evidence checks as adaptive.

This does not delegate a task graph or choose a strategy dynamically. It applies
bounded, deterministic validation/retry to every availability response so the
adaptive architecture is not compared against an intentionally unsafe baseline.
"""
from .common import candidate_ids, rank
from .contracts import outcome
from .toolbox import ToolError


def _valid_availability(value, req, parking_id):
    if not isinstance(value, dict):
        return False
    if value.get("parking_id") != parking_id:
        return False
    if (value.get("start_at"), value.get("end_at")) != (req.start_at, req.end_at):
        return False
    slots = value.get("slots")
    if not isinstance(slots, list):
        return False
    codes = [slot.get("slot_code") for slot in slots if isinstance(slot, dict)]
    return len(codes) == len(slots) and len(codes) == len(set(codes)) and all(
        isinstance(code, str) and code for code in codes
    )


def _availability(tools, parking_id):
    attempts = 1 + max(0, int(getattr(tools.budget, "max_retries", 1)))
    for attempt in range(attempts):
        value, _ = tools.call("availability", parking_id=parking_id)
        if _valid_availability(value, tools.req, parking_id):
            return value["slots"]
        if attempt + 1 >= attempts:
            raise ToolError("invalid_evidence", "availability response did not match request")
        tools.retries += 1
    return []


def run(tools, model=None, flags=None):
    """Run a fixed sequence with bounded evidence re-verification and safe writes."""
    for _ in range(3):
        req = tools.req
        try:
            found, _ = tools.call("search") if req.destination else ([], 0)
            ids = candidate_ids(req, found)
            available = {}
            for pid in ids:
                try:
                    available[pid] = _availability(tools, pid)
                except ToolError as exc:
                    if exc.kind == "budget":
                        raise
                    continue
                if tools.events or (req.preference == "nearest" and available[pid]):
                    break
            if tools.poll_events():
                continue
            options = rank(req, ids, available)
            if not options:
                return outcome("NO_AVAILABILITY")
            pid, slot, _ = options[0]
            if not req.intent.startswith("book"):
                return outcome("RECOMMENDED", pid, slot)
            for pid, slot, _ in options[:6]:
                try:
                    held, _ = tools.call("hold", parking_id=pid, slot_code=slot)
                    break
                except ToolError as exc:
                    if exc.kind not in {"conflict", "gone"}:
                        raise
            else:
                return outcome("FAILED")
            rid = held["reservation_id"]
            if req.intent != "book_and_pay":
                return outcome("HELD", pid, slot, rid)
            try:
                tools.call("pay", reservation_id=rid)
                return outcome("PAID", pid, slot, rid)
            except ToolError:
                try:
                    verified, _ = tools.call("booking_status", reservation_id=rid)
                except ToolError:
                    return outcome("UNCERTAIN", pid, slot, rid)
                return outcome("PAID" if verified.get("payment_status") == "SUCCEEDED" else "UNCERTAIN",
                               pid, slot, rid)
        except ToolError:
            return outcome("FAILED")
    return outcome("FAILED")
