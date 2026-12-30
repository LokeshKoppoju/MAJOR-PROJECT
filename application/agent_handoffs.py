"""Internal typed handoffs for ParkFlow's in-process specialists.

Messages contain data only: neither the intent stage nor handoff payloads can
choose Python handlers, URLs, or credentials. The HTTP gateway remains the
trusted Safety + executor boundary.
"""
from copy import deepcopy
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

SEARCH_TOOLS = frozenset({'search_parking', 'search_parking_filtered'})
WRITE_TOOLS = frozenset({'create_hold', 'cancel_booking', 'confirm_booking'})
MAX_STEPS = 6
MAX_CANDIDATES = 20


class Handoff(BaseModel):
    model_config = ConfigDict(strict=True, extra='forbid', frozen=True)
    job_id: str = Field(default_factory=lambda: str(uuid4()))
    tool: str = Field(min_length=1, max_length=64)
    phase: Literal['read', 'write']
    arguments: dict[str, str] = Field(max_length=16)

    @classmethod
    def for_tool(cls, tool, args, phase=None):
        expected = 'write' if tool in WRITE_TOOLS else 'read'
        try:
            value = cls(tool=tool, arguments=args, phase=expected if phase is None else phase)
        except ValidationError:
            raise HTTPException(422, 'Invalid specialist task envelope') from None
        if value.phase != expected or any(len(k) > 64 or len(v) > 512 for k, v in value.arguments.items()):
            raise HTTPException(422, 'Invalid specialist tool arguments or phase')
        return value


class IntentResult(BaseModel):
    model_config = ConfigDict(strict=True, extra='ignore')
    intent: str = Field(default='unknown', max_length=64)
    status: Literal['NEEDS_CLARIFICATION', 'READY_FOR_SAFETY_REVIEW',
                    'BLOCKED_UNSUPPORTED_CONSTRAINTS', 'REJECTED_INVALID_MODEL_OUTPUT',
                    'REJECTED_INVALID_INPUT']
    proposed_tool_calls: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_STEPS)


class IntentSpecialist:
    """Call the trusted, schema-validating planner once and validate its handoff."""

    def interpret(self, plan, text, context):
        result = plan(text, context)
        try:
            valid = IntentResult.model_validate(result)
        except ValidationError:
            raise HTTPException(422, 'Invalid intent result or Supervisor step limit exceeded') from None
        return result, valid


class DiscoveryBatch(BaseModel):
    model_config = ConfigDict(strict=True, extra='allow')
    source: Literal['parking_network_http_pms']
    results: list[dict[str, Any]] = Field(max_length=MAX_CANDIDATES)

    @classmethod
    def from_executor(cls, value):
        try:
            batch = cls.model_validate(value)
        except ValidationError:
            raise HTTPException(502, 'Invalid Network discovery result') from None
        ids = [row.get('parking_id') for row in batch.results]
        if any(not isinstance(pid, str) or not 1 <= len(pid) <= 128 for pid in ids) or len(set(ids)) != len(ids):
            raise HTTPException(502, 'Invalid Network facility identities')
        return batch


class RecommendationSpecialist:
    """Only enrich and reorder a backed discovery batch using a trusted ranker."""

    _enrichment = frozenset({'recommendation', 'bookable_from_this_gateway'})

    def rank(self, task, verified_result, recommend, context=None):
        batch = DiscoveryBatch.from_executor(verified_result)
        evidence = deepcopy(batch.model_dump())
        originals = {row['parking_id']: row for row in evidence['results']}
        context = context or {}
        preferences = [x.strip() for x in task.arguments.get('features', '').split(',') if x.strip()]
        soft_features = context.get('preferred_features') or []
        if not isinstance(soft_features, list):
            soft_features = []
        soft_features = [x for x in soft_features if isinstance(x, str)]
        budget = context.get('max_budget_minor')
        max_distance = context.get('max_distance_meters')
        price_min = context.get('preferred_price_min_minor')
        price_max = context.get('preferred_price_max_minor')
        preference = context.get('price_preference') or 'balanced'
        ranked = DiscoveryBatch.from_executor(recommend(
            deepcopy(evidence), task.arguments['vehicle_type'], 15, preferences,
            budget, max_distance, soft_features, price_min, price_max, preference,
        ))
        ranked = ranked.model_dump()
        if ({k: v for k, v in ranked.items() if k != 'results'}
                != {k: v for k, v in evidence.items() if k != 'results'}):
            raise HTTPException(502, 'Recommendation changed Network metadata')
        summaries = []
        for row in ranked['results']:
            pid = row['parking_id']
            def facts(values):
                return {k: v for k, v in values.items() if k not in self._enrichment}
            if pid not in originals or facts(row) != facts(originals[pid]):
                raise HTTPException(502, 'Recommendation changed authoritative facility evidence')
            item = row.get('recommendation')
            if isinstance(item, dict) and isinstance(item.get('reason'), str):
                summaries.append({'parking_id': pid, 'reason': item['reason'], 'source': 'parking_network'})
        return ranked, summaries


class SlotEvidence(BaseModel):
    model_config = ConfigDict(strict=True, extra='allow')
    slot_code: str = Field(min_length=1, max_length=128)


class AvailabilityEvidence(BaseModel):
    model_config = ConfigDict(strict=True, extra='allow')
    slots: list[SlotEvidence] = Field(max_length=2000)


class ReservationEvidence(BaseModel):
    model_config = ConfigDict(strict=True, extra='allow')
    reservation_id: str = Field(min_length=1, max_length=128)


def check_read_evidence(task, result):
    """Verify the authoritative receipt contains the evidence requested by the job."""
    try:
        if task.tool == 'list_facilities':
            if not isinstance(result, dict) or result.get('source') != 'parking_network_http' or not isinstance(result.get('facilities'), list):
                raise ValueError('Invalid directory')
            ids = [r['parking_id'] for r in result['facilities']]
            if len(ids) != len(set(ids)):
                raise ValueError('Duplicate facility')
        elif task.tool == 'facility_inventory':
            if (not isinstance(result, dict) or result.get('source') != 'network_pms'
                or result.get('facility', {}).get('parking_id') != task.arguments['parking_id']
                or not isinstance(result.get('slots'), list)):
                raise ValueError('Invalid inventory')
        elif task.tool in SEARCH_TOOLS:
            DiscoveryBatch.from_executor(result)
        elif task.tool in {'get_available_slots', 'get_available_slots_filtered'}:
            values = AvailabilityEvidence.model_validate(result)
            codes = [slot.slot_code for slot in values.slots]
            if len(set(codes)) != len(codes):
                raise ValueError('Duplicate PMS slot codes')
        elif task.tool == 'get_facility':
            if not isinstance(result,dict) or result.get('parking_id')!=task.arguments.get('parking_id') or not isinstance(result.get('name'),str):
                raise ValueError('Mismatched Network facility')
        elif task.tool == 'get_slot_status':
            if SlotEvidence.model_validate(result).slot_code != task.arguments.get('slot_code'):
                raise ValueError('Mismatched PMS slot code')
        elif task.tool == 'get_booking':
            if ReservationEvidence.model_validate(result).reservation_id != task.arguments.get('reservation_id'):
                raise ValueError('Mismatched PMS reservation ID')
    except (ValueError, ValidationError):
        raise HTTPException(502, 'Result did not match the authoritative tool request') from None
