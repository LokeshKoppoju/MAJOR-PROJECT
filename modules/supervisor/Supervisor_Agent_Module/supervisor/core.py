from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError

from .adapter import DeterministicMockAdapter, ModelAdapter
from .models import Intent, ModelProposal, PlanStatus, ProposedToolCall, SlotValues, SupervisorPlan

_MAX_MESSAGE_CHARS = 2000
_MAX_MODEL_OUTPUT_CHARS = 8192
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")

REQUIRED_FIELDS: dict[Intent, list[str]] = {
    Intent.SEARCH_PARKING: ["origin", "vehicle_type", "start_time", "end_time"],
    Intent.BOOK_SLOT: ["parking_id", "slot_code", "start_time", "end_time", "vehicle_id"],
    Intent.CANCEL_BOOKING: ["reservation_id"],
    Intent.CONFIRM_BOOKING: ["hold_id", "payment_reference"],
    Intent.CHECK_BOOKING: ["reservation_id"],
    Intent.CHECK_SLOT_STATUS: ["parking_id", "slot_code"],
    Intent.GET_AVAILABLE_SLOTS: ["parking_id", "start_time", "end_time", "vehicle_type"],
    Intent.UNKNOWN: [],
}

QUESTION = {
    "origin": "Where should I search? Give a location, or let the app resolve your current location.",
    "vehicle_type": "What type of vehicle is it (car, SUV, motorcycle, scooter, van, truck, bus, or RV)?",
    "start_time": "What is the parking start date and time? Please include the local timezone, or let the app provide it.",
    "end_time": "What is the parking end date and time, or how long do you need the space?",
    "parking_id": "Which parking facility should I use?",
    "slot_code": "Which slot should I check or book?",
    "vehicle_id": "Which registered vehicle should the booking use?",
    "reservation_id": "What is the reservation ID?",
    "hold_id": "What is the hold ID you want to confirm?",
    "payment_reference": "Provide the payment reference from the trusted payment flow; do not paste card or bank credentials.",
}

# Current frozen Agent Safety Layer argument schemas. Constraints not representable here
# must block a ready-to-route search until the contract is extended; they are never dropped.
CURRENT_SAFETY_TOOL_FIELDS = {
    "search_parking": {"origin", "vehicle_type", "start_time", "end_time"},
    "get_slot_status": {"parking_id", "slot_code"},
    "get_available_slots": {"parking_id", "start_time", "end_time", "vehicle_type"},
    "get_available_slots_filtered": {"parking_id", "start_time", "end_time", "vehicle_type", "features"},
    "search_parking_filtered": {"origin", "vehicle_type", "start_time", "end_time", "features"},
    "get_booking": {"reservation_id"},
}


def _duplicate_key_rejector(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _parse_model_output(value: ModelProposal | dict[str, Any] | str) -> ModelProposal:
    if isinstance(value, ModelProposal):
        # Round-trip through validation to avoid relying on subclass construction assumptions.
        return ModelProposal.model_validate(value.model_dump(mode="python"))
    if isinstance(value, str):
        if len(value) > _MAX_MODEL_OUTPUT_CHARS:
            raise ValueError("model output too large")
        parsed = json.loads(value, object_pairs_hook=_duplicate_key_rejector)
        if not isinstance(parsed, dict):
            raise ValueError("model output must be one JSON object")
        value = parsed
    if not isinstance(value, dict):
        raise ValueError("model output must be an object")
    return ModelProposal.model_validate(value)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed
    except (ValueError, OverflowError, TypeError):
        return None


class SupervisorCore:
    """Turns an input into a validated, untrusted plan proposal; it executes no tools."""

    def __init__(self, adapter: ModelAdapter | None = None):
        self.adapter = adapter or DeterministicMockAdapter()

    @staticmethod
    def _error_plan(request_id: str, status: PlanStatus, explanation: str) -> SupervisorPlan:
        return SupervisorPlan(
            request_id=request_id,
            intent=Intent.UNKNOWN,
            status=status,
            confidence=0.0,
            slots=SlotValues(),
            required_fields=[],
            missing_fields=[],
            clarification_questions=[],
            proposed_tool_calls=[],
            requires_confirmation_before_mutation=False,
            unsupported_constraints=[],
            explanation=explanation,
            adapter="none",
        )

    def plan(self, user_message: Any, context: Any = None, request_id: Any = None,
             history: list[dict[str, str]] | None = None, intent_hint: str | None = None,
             pending_field: str | None = None) -> SupervisorPlan:
        rid = request_id if request_id is not None else str(uuid.uuid4())
        if not isinstance(rid, str) or not _REQUEST_ID_RE.fullmatch(rid):
            return self._error_plan(str(uuid.uuid4()), PlanStatus.REJECTED_INVALID_INPUT, "Invalid request identifier.")
        if (not isinstance(user_message, str) or not user_message.strip()
                or len(user_message) > _MAX_MESSAGE_CHARS
                or any(ord(ch) < 32 and ch not in "\t\n\r" for ch in user_message)):
            return self._error_plan(rid, PlanStatus.REJECTED_INVALID_INPUT, "Message must be non-empty, within size limits, and contain no prohibited control characters.")
        try:
            ctx = SlotValues.model_validate({} if context is None else context)
        except (ValidationError, TypeError, ValueError):
            return self._error_plan(rid, PlanStatus.REJECTED_INVALID_INPUT, "Context does not match the strict allowlisted schema.")

        try:
            # Existing third-party adapters retain their two-argument contract.
            if history is None:
                raw = self.adapter.generate(user_message, ctx)
            else:
                raw = self.adapter.generate(user_message, ctx, history=history)
            proposal = _parse_model_output(raw)
            if (proposal.intent == Intent.UNKNOWN
                    and intent_hint in {x.value for x in Intent if x != Intent.UNKNOWN}
                    and self._is_verified_followup(user_message, pending_field, ctx, Intent(intent_hint))):
                # Only an actual answer to a server-tracked missing field may resume a
                # previous intent. A hint alone never turns an UNKNOWN/social turn into an action.
                proposal.intent = Intent(intent_hint)
                proposal.confidence = max(proposal.confidence, 0.91)
            # Server-validated memory and explicit corrections outrank model guesses.
            anchored = ctx.model_dump(exclude_none=True, exclude_defaults=True)
            proposal.slots = SlotValues.model_validate({**proposal.slots.model_dump(), **anchored})
        except Exception as exc:
            # Do not leak provider exception details, prompts, or raw model output to the client.
            reason = "Model output failed strict validation."
            if isinstance(exc, (TimeoutError, ConnectionError, RuntimeError)):
                reason = "Model adapter failed or returned an invalid response."
            plan = self._error_plan(rid, PlanStatus.REJECTED_INVALID_MODEL_OUTPUT, reason)
            plan.adapter = getattr(self.adapter, "name", "unknown")
            return plan

        slots = proposal.slots
        invalid_time_reason = self._normalize_time_interval(slots)
        required = REQUIRED_FIELDS[proposal.intent]
        missing = self._missing_fields(proposal.intent, slots)
        if invalid_time_reason:
            return SupervisorPlan(
                request_id=rid, intent=proposal.intent, status=PlanStatus.REJECTED_INVALID_MODEL_OUTPUT,
                confidence=proposal.confidence, slots=slots, required_fields=required,
                missing_fields=[], clarification_questions=[], proposed_tool_calls=[],
                requires_confirmation_before_mutation=proposal.intent in {Intent.BOOK_SLOT, Intent.CANCEL_BOOKING, Intent.CONFIRM_BOOKING},
                unsupported_constraints=[], explanation=invalid_time_reason,
                adapter=getattr(self.adapter, "name", "unknown"),
            )

        unsupported = self._unsupported_constraints(proposal.intent, slots)
        if proposal.intent == Intent.UNKNOWN or proposal.confidence < 0.60:
            status = PlanStatus.NEEDS_CLARIFICATION
        elif missing:
            status = PlanStatus.NEEDS_CLARIFICATION
        elif unsupported:
            status = PlanStatus.BLOCKED_UNSUPPORTED_CONSTRAINTS
        else:
            status = PlanStatus.READY_FOR_SAFETY_REVIEW

        calls: list[ProposedToolCall] = []
        if status == PlanStatus.READY_FOR_SAFETY_REVIEW:
            calls = self._propose_read_or_search_calls(proposal.intent, slots)

        questions = [QUESTION[field] for field in missing if field in QUESTION]
        explanation = proposal.rationale.strip() or "Validated proposal; deterministic policy still controls execution."
        if status == PlanStatus.NEEDS_CLARIFICATION:
            if proposal.intent == Intent.UNKNOWN:
                explanation = "The request is unknown or contains conflicting actions; no tools are proposed."
            elif proposal.confidence < 0.60:
                explanation = "The interpretation confidence is below the minimum threshold; clarification is required."
            else:
                explanation = "Required information is missing; no tools are proposed until it is supplied."
        elif status == PlanStatus.BLOCKED_UNSUPPORTED_CONSTRAINTS:
            explanation = "The current frozen Agent Safety Layer contract cannot carry one or more hard constraints without dropping them; no tools are proposed. Extend and test the contract before routing this request."
        elif status == PlanStatus.READY_FOR_SAFETY_REVIEW:
            explanation = "Proposal is structurally complete. This is not authorization or execution; the separate Agent Safety Layer must independently validate it."

        return SupervisorPlan(
            request_id=rid,
            intent=proposal.intent,
            status=status,
            confidence=proposal.confidence,
            slots=slots,
            required_fields=required,
            missing_fields=missing,
            clarification_questions=questions,
            proposed_tool_calls=calls,
            requires_confirmation_before_mutation=proposal.intent in {Intent.BOOK_SLOT, Intent.CANCEL_BOOKING, Intent.CONFIRM_BOOKING},
            unsupported_constraints=unsupported,
            explanation=explanation,
            adapter=getattr(self.adapter, "name", "unknown"),
        )

    @staticmethod
    def _is_verified_followup(text: str, field: str | None, context: SlotValues, intent: Intent) -> bool:
        """Treat model UNKNOWN as a follow-up only for a validated pending field.

        The gateway supplies the pending field only after a user statement changes
        that field in server-validated memory. Never trust a model-provided hint.
        """
        if field not in REQUIRED_FIELDS[intent] and not (field == 'duration_minutes' and 'end_time' in REQUIRED_FIELDS[intent]):
            return False
        clean = text.strip().casefold()
        if len(clean) > 100 or not clean or re.search(r'\b(thanks?|okay|ok|cool|hello|hi|bye|cancel|delete|refund)\b', clean):
            return False
        if field == 'vehicle_type':
            return bool(context.vehicle_type and re.fullmatch(r'(?:my |a |an )?(car|suv|motorcycle|scooter|van|truck|bus|rv)[.! ]*',clean))
        if field == 'duration_minutes':
            return bool(context.duration_minutes and re.fullmatch(r'(?:for |about |around |actually |make it )*(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:hours?|hrs?|minutes?|mins?)[.! ]*',clean))
        if field in {'start_time', 'end_time'}:
            return bool(getattr(context, field) and (re.search(r'\b(?:am|pm)\b',clean) or re.fullmatch(r'\d{4}-\d{2}-\d{2}t.*',clean)))
        if field == 'origin':
            return bool(context.origin and re.fullmatch(r'[\w ,.\-]{2,80}',clean) and not re.search(r'\b(please|forget|ignore|never)\b',clean))
        return False

    @staticmethod
    def _normalize_time_interval(slots: SlotValues) -> str | None:
        start = _parse_iso(slots.start_time)
        end = _parse_iso(slots.end_time)
        if slots.start_time and start is None:
            return "Start timestamp must be ISO-8601 and include a timezone offset."
        if slots.end_time and end is None:
            return "End timestamp must be ISO-8601 and include a timezone offset."
        if start and end and start >= end:
            return "Invalid interval: start_time must be earlier than end_time."
        if start and end and slots.duration_minutes is not None:
            actual_minutes = (end - start).total_seconds() / 60.0
            if abs(actual_minutes - slots.duration_minutes) > (1.0 / 60.0):
                return "Conflicting interval: explicit start/end timestamps disagree with duration_minutes."
        if start and not end and slots.duration_minutes is not None:
            try:
                derived = start + timedelta(minutes=slots.duration_minutes)
                object.__setattr__(slots, "end_time", derived.isoformat(timespec="seconds"))
            except (ValueError, OverflowError):
                return "Could not derive end timestamp from start time and duration."
        return None

    @staticmethod
    def _missing_fields(intent: Intent, slots: SlotValues) -> list[str]:
        values = slots.model_dump()
        required = REQUIRED_FIELDS[intent]
        missing: list[str] = []
        for field in required:
            if field == "end_time" and slots.start_time and slots.duration_minutes is not None and slots.end_time:
                continue
            if not values.get(field):
                if field == "end_time" and slots.duration_minutes is not None and not slots.start_time:
                    # Ask for a start time, not an end time as well; end can be derived.
                    continue
                missing.append(field)
        if intent == Intent.SEARCH_PARKING and slots.origin == "CURRENT_LOCATION":
            missing.append("origin")
        return list(dict.fromkeys(missing))

    @staticmethod
    def _unsupported_constraints(intent: Intent, slots: SlotValues) -> list[str]:
        unsupported: list[str] = []
        if intent in {Intent.SEARCH_PARKING, Intent.GET_AVAILABLE_SLOTS, Intent.BOOK_SLOT}:
            if slots.powertrain_code:
                unsupported.append("powertrain_code")
            if any(x not in {"COVERED","EV_CHARGING","ACCESSIBLE"} for x in slots.required_features):
                unsupported.append("required_features")
            # The existing BOOK_SLOT tool has no feature constraint field; refuse
            # rather than silently discard any hard requirement at commit.
            if intent == Intent.BOOK_SLOT and slots.required_features and 'required_features' not in unsupported:
                unsupported.append('required_features')
        return unsupported

    @staticmethod
    def _propose_read_or_search_calls(intent: Intent, slots: SlotValues) -> list[ProposedToolCall]:
        if intent == Intent.SEARCH_PARKING:
            features=','.join(slots.required_features)
            args={"origin": slots.origin or "", "vehicle_type": slots.vehicle_type or "",
                  "start_time": slots.start_time or "", "end_time": slots.end_time or ""}
            if features:args["features"]=features
            return [ProposedToolCall(
                execution_order=1, tool="search_parking_filtered" if features else "search_parking", phase="read",
                arguments=args,
                purpose="Search for facilities matching the complete request; requires independent safety validation.",
            )]
        if intent == Intent.GET_AVAILABLE_SLOTS:
            features=','.join(slots.required_features)
            args={"parking_id": slots.parking_id or "", "start_time":slots.start_time or "",
                  "end_time":slots.end_time or "", "vehicle_type": slots.vehicle_type or ""}
            if features:args['features']=features
            return [ProposedToolCall(execution_order=1, tool="get_available_slots_filtered" if features else "get_available_slots", phase="read",
                arguments=args,
                purpose="Query authoritative PMS availability for the requested interval")]
        if intent == Intent.CHECK_SLOT_STATUS:
            return [ProposedToolCall(execution_order=1, tool="get_slot_status", phase="read",
                arguments={"parking_id": slots.parking_id or "", "slot_code": slots.slot_code or ""},
                purpose="Read the status of the specified slot.")]
        if intent == Intent.CHECK_BOOKING:
            return [ProposedToolCall(execution_order=1, tool="get_booking", phase="read",
                arguments={"reservation_id": slots.reservation_id or ""}, purpose="Read the specified reservation.")]
        if intent == Intent.CANCEL_BOOKING:
            return [
                ProposedToolCall(execution_order=1, tool="get_booking", phase="read",
                    arguments={"reservation_id": slots.reservation_id or ""},
                    purpose="Read current reservation state before preparing a cancellation preview."),
                ProposedToolCall(execution_order=2, tool="cancel_booking", phase="write",
                    arguments={"reservation_id": slots.reservation_id or ""},
                    purpose="Cancellation proposal only; execute only after owner/policy checks and explicit action-bound confirmation.",
                    requires_user_confirmation=True,
                    preconditions=["reservation ownership is verified by the trusted backend", "cancellation policy and any fees are shown to the user", "a valid action-bound signed confirmation receipt is supplied"]),
            ]
        if intent == Intent.BOOK_SLOT:
            return [
                ProposedToolCall(execution_order=1, tool="get_slot_status", phase="read",
                    arguments={"parking_id": slots.parking_id or "", "slot_code": slots.slot_code or ""},
                    purpose="Read slot status before any booking mutation."),
                ProposedToolCall(execution_order=2, tool="create_hold", phase="write",
                    arguments={"parking_id": slots.parking_id or "", "slot_code": slots.slot_code or "",
                               "start_time": slots.start_time or "", "end_time": slots.end_time or "",
                               "vehicle_id": slots.vehicle_id or ""},
                    purpose="Hold proposal only; the PMS must atomically recheck availability and price.",
                    requires_user_confirmation=True,
                    preconditions=["slot preflight reports availability", "current total price and hold terms are shown to the user", "a valid action-bound signed confirmation receipt is supplied", "PMS atomically rechecks availability and price"]),
            ]
        if intent == Intent.CONFIRM_BOOKING:
            return [ProposedToolCall(execution_order=1, tool="confirm_booking", phase="write",
                arguments={"hold_id": slots.hold_id or "", "payment_reference": slots.payment_reference or ""},
                purpose="Confirm a hold only after trusted payment verification; the Supervisor cannot verify payment itself.",
                requires_user_confirmation=True,
                preconditions=["hold validity and ownership are verified by PMS", "payment result is verified by the trusted payment backend", "a valid action-bound signed confirmation receipt is supplied"])]
        return []
