"""Session-owned, bounded conversational state for the existing Supervisor/Safety pipeline.

No model output grants permissions. Network/PMS reads and writes go through the
same Safety validation and trusted executor used by the original gateway.
"""
from __future__ import annotations

import datetime as dt
import json
from decimal import Decimal, InvalidOperation
import re
import secrets
import threading
import time
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import integration as services
from .payment_contract import PAYMENT_REVIEW_MARKER
from .agent_runtime import run_message, record, start, finish, dispatch, TO_AGENT
from supervisor.models import Intent, SlotValues

TZ = ZoneInfo('Asia/Kolkata')  # Current two seeded facilities; never infer other facility timezones.
EXPIRES = 24 * 3600
MAX_TURNS = 24
_locks: dict[str, threading.RLock] = {}
_mutex = threading.Lock()


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    role: str = Field(pattern='^(user|assistant)$')
    content: str = Field(min_length=1, max_length=1500)
    at: int


class ChatState(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    conversation_id: str = Field(pattern='^[a-f0-9]{32}$')
    intent: str = Field(default='search_parking', max_length=40)
    status: str = Field(default='COLLECTING_INFORMATION', max_length=50)
    messages: list[ChatTurn] = Field(default_factory=list, max_length=MAX_TURNS)
    slots: SlotValues = Field(default_factory=SlotValues)
    revision: int = Field(default=0, ge=0)
    date_hint: str | None = None
    pending_wall_time: str | None = None
    pending_question: str | None = None
    facilities: list[dict] = Field(default_factory=list, max_length=20)
    available_slots: list[dict] = Field(default_factory=list, max_length=80)
    selected_facility: str | None = None
    recommended_facility: str | None = None
    search_goal: Literal['closest', 'quote', 'hold', 'closest_quote', 'closest_hold'] | None = None
    selected_slot: str | None = None
    directory_selection: str | None = None
    directory_listed: bool = False
    current_snapshot: bool = False
    single_slot_offer: str | None = None
    facility_timezone: str = 'Asia/Kolkata'
    pending_action: str | None = None
    pending_receipt_hash: str | None = None
    booking_id: str | None = None
    payment_completed: bool = False
    payment_checkout_url: str | None = None


def new_state():
    return ChatState(conversation_id=secrets.token_hex(16))


def locked(session_hash):
    with _mutex:
        return _locks.setdefault(session_hash, threading.RLock())


def load(dbconn, session_hash, uid):
    with dbconn() as db:
        row = db.execute('SELECT state_json,updated_at FROM conversation_state WHERE session_hash=? AND user_id=?',
                         (session_hash, uid)).fetchone()
    if not row or not row['state_json'] or int(time.time()) - row['updated_at'] > EXPIRES:
        return new_state()
    try:
        return ChatState.model_validate_json(row['state_json'])
    except (ValueError, ValidationError):
        return new_state()


def save(dbconn, session_hash, uid, state):
    state.messages = state.messages[-MAX_TURNS:]
    raw = state.model_dump_json()
    if len(raw) > 55_000:
        # Drop old history before truncating untrusted model-derived result cards.
        state.messages = state.messages[-10:]
        state.facilities = state.facilities[:8]
        state.available_slots = state.available_slots[:20]
        raw = state.model_dump_json()
    with dbconn() as db:
        if state.pending_receipt_hash:
            db.execute('UPDATE approvals SET chat_session=? WHERE receipt=? AND user_id=? AND state=?',
                (session_hash,state.pending_receipt_hash,uid,'READY'))
        db.execute('DELETE FROM conversation_state WHERE updated_at<?',(int(time.time())-EXPIRES,))
        db.execute('INSERT INTO conversation_state(session_hash,user_id,slots_json,updated_at,state_json) VALUES (?,?,?,?,?) '
                   'ON CONFLICT(session_hash) DO UPDATE SET user_id=excluded.user_id,slots_json=excluded.slots_json,'
                   'updated_at=excluded.updated_at,state_json=excluded.state_json',
                   (session_hash, uid, state.slots.model_dump_json(), int(time.time()), raw))


def append(state, role, content):
    state.revision += 1
    state.messages.append(ChatTurn(role=role, content=str(content)[:1500], at=int(time.time())))
    state.messages = state.messages[-MAX_TURNS:]


def view(state, message='', cards=None, confirmation=None, mode=None):
    if cards is None:
        if state.status in {'SLOTS_AVAILABLE','AWAITING_CONFIRMATION'}: cards=_card_slots(state.available_slots)
        elif state.status=='AWAITING_SELECTION': cards=_card_facilities(state.facilities)
    from .model_connection import connection
    return {'conversation_id': state.conversation_id, 'revision':state.revision, 'status':state.status,
            'model_connection':connection.status() if services.MODE != 'deterministic_test' else {'inference_verified':False},
            'message': message, 'messages':[t.model_dump() for t in state.messages],
            'cards':cards or [], 'confirmation':confirmation,
            'waiting_for_user': state.status in {'COLLECTING_INFORMATION','AWAITING_SELECTION','AWAITING_CONFIRMATION','PAYMENT_PENDING'},
            'pending_payment':bool(state.booking_id and not state.payment_completed and not state.pending_action),
            'payment_checkout_url':state.payment_checkout_url,
            'booking_id':state.booking_id,
            'mode':mode or (__import__('application.model_connection',fromlist=['execution_mode']).execution_mode(False)
                             if services.MODE != 'deterministic_test' else 'TEST_SIMULATION')}


# "around 6 pm", "in two hours" or "in the evening" describe a time, not a place.
_NOT_A_PLACE = re.compile(
    r'^(?:\d{1,2}(?::\d{2})?\s*(?:am|pm|o.?clock|hours?|hrs?|minutes?|mins?)?$'
    r'|\d{1,2}(?::\d{2})?\s*(?:am|pm)\b'
    r'|(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve)(?:$|\s+(?:am|pm|o.?clock|hours?|minutes?|for)\b)'
    r'|(?:the )?(?:morning|afternoon|evening|night)$|noon\b|midnight\b|an? (?:hour|couple|few)\b|half\b)')


_UNIT = r'(hours?|hrs?|minutes?|mins?)'
_AMOUNT = r'(half an|an?|\d+(?:\.\d+)?|one|two|three|four|five|six)'
_WORDS = {'half an': .5, 'a': 1, 'an': 1, 'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6}
_OBJECT = r'(?:\s+(?:the|my|it|booking|stay|duration|parking|time|reservation))*'
_ADJUSTMENTS = (
    ('duration', 1, rf'\b(?:extend|increase|lengthen){_OBJECT}\s+by\s+{_AMOUNT}\s*{_UNIT}\b'),
    ('duration', -1, rf'\b(?:shorten|reduce|decrease){_OBJECT}\s+by\s+{_AMOUNT}\s*{_UNIT}\b'),
    ('duration', 1, rf'\b(?:add|another|extra)\s+{_AMOUNT}\s*(?:more\s+)?{_UNIT}\b'),
    ('duration', 1, rf'\b{_AMOUNT}\s*{_UNIT}\s+(?:longer|more|extra)\b'),
    ('duration', -1, rf'\b{_AMOUNT}\s*{_UNIT}\s+(?:shorter|less)\b'),
    ('start', 1, rf'\b{_AMOUNT}\s*{_UNIT}\s+later\b'),
    ('start', -1, rf'\b{_AMOUNT}\s*{_UNIT}\s+earlier\b'),
)
_CLOCK = r'(?:1[0-2]|0?[1-9])(?::[0-5]\d)?\s*(?:am|pm)'
_SUPERSEDED = (rf'\b(?:instead of|rather than|not|(?:initially|originally|earlier i) (?:asked for|said))'
               rf'\s+(?:at\s+)?(?:{_CLOCK}|today|tomorrow)\b')
_CORRECTION = r'\b(?:change (?:it|that|the (?:start |arrival )?time)(?: to)?|make (?:it|that)|actually|i meant|correction)\b'


def relative_adjustments(text):
    """Return (remaining text, duration delta, start delta) in minutes."""
    duration = shift = 0
    for kind, sign, pattern in _ADJUSTMENTS:
        for match in list(re.finditer(pattern, text, re.I)):
            amount = _WORDS.get(match.group(1).lower()) or float(match.group(1))
            minutes = round(sign * amount * (60 if match.group(2).lower().startswith('h') else 1))
            if kind == 'duration':
                duration += minutes
            else:
                shift += minutes
        text = re.sub(pattern, ' ', text, flags=re.I)
    return text, duration, shift


def _shared_meridiem(match):
    first, second, half = int(match[1].split(':')[0]) % 12, int(match[3].split(':')[0]) % 12, match[4]
    other = 'am' if half == 'pm' else 'pm'
    return f'from {match[1]} {half if first < second else other} {match[2]} {match[3]} {half}'


def unverifiable_conditions(text):
    """Conditions ParkFlow cannot enforce. Tell the customer instead of dropping them."""
    notes = []
    if re.search(r'\b(?:cctv|cameras?|secure|security|guarded)\b', text, re.I):
        notes.append('I can’t verify CCTV or security measures from the facility records.')
    if re.search(r'\bprice difference\b|\bsimilar(?:ly)? (?:in )?pric', text, re.I):
        notes.append('I can’t apply a “closest if prices are similar” rule automatically, so compare distance and price on the cards.')
    return notes


def explicit_updates(text, state, now=None):
    """Parse only explicit, conservative facts. No geocoder or fictitious local position."""
    zone=ZoneInfo(state.facility_timezone)
    now = (now.astimezone(zone) if now is not None else dt.datetime.now(zone))
    t = text.casefold().strip()
    # Browser dictation commonly emits 4:00 p.m. or 4 p m.
    t = re.sub(r'\b([ap])\s*\.\s*m\s*\.?', r'\1m', t)
    t = re.sub(r'\b([ap])\s+m\b', r'\1m', t)
    t, duration_delta, start_delta = relative_adjustments(t)
    t = re.sub(_SUPERSEDED, ' ', t)
    t = re.sub(r'\bfrom\s+(\d{1,2}(?::\d{2})?)\s+(to|until)\s+(\d{1,2}(?::\d{2})?)\s*(am|pm)\b', _shared_meridiem, t)
    fields = state.slots.model_dump(exclude_none=True)
    before={k:fields.get(k) for k in ('origin','vehicle_type','start_time','end_time','duration_minutes','required_features','preferred_features','max_budget_minor','preferred_price_min_minor','preferred_price_max_minor','max_distance_meters','price_preference')}
    old_start = fields.get('start_time')
    previous_intent=state.intent
    if state.directory_selection and re.search(r'\b(?:find|search|recommend)\b.{0,40}\bparking\b',t):
        state.directory_selection=None
    if re.search(r'\b(find|search|need|looking for)\b.{0,40}\b(parking|space|spot)\b', t):
        state.intent = 'search_parking'
    if re.search(r'\b(cancel|delete)\b.{0,30}\b(booking|reservation|hold)\b',t):
        state.intent = 'cancel_booking'
    if state.intent!=previous_intent:
        state.facilities=[];state.available_slots=[];state.selected_facility=None;state.selected_slot=None
        state.recommended_facility=None
        state.pending_action=None;state.pending_receipt_hash=None
    if 'my current location' in t or 'near me' in t or t == 'my location':
        fields.pop('origin',None)
        state.pending_question='LOCATION_PERMISSION'
    # Resolve spoken destinations against the current Network, never demo fixtures.
    location = re.search(r'\b(?:near|around|visiting|heading to|in)\s+(.+?)(?=\s+(?:tomorrow|today|at \d|from \d|between \d|for \d|for (?:one|two|three|four)|with |and )|[,.!?]|$)', t)
    candidate = location.group(1).strip() if location else None
    if candidate and re.match(r'^(?:my |the |a )?(?:budget|price|cost|total|range|covered|ev\b|parking)', candidate):
        pass  # "in my budget" or "similar in price" is not a destination
    elif candidate and candidate.startswith('my ') and candidate != 'my current location':
        # "near my office": the place is unknown to us, so ask instead of inventing it.
        fields.pop('origin', None)
    elif candidate and len(candidate) <= 120 and not _NOT_A_PLACE.match(candidate):
        fields['origin'] = candidate.title()
        state.pending_question = None
    coord = re.search(r'(?<!\d)(-?\d{1,2}(?:\.\d{1,7})?)\s*,\s*(-?\d{1,3}(?:\.\d{1,7})?)(?!\d)',t)
    if coord:
        lat,lon = map(float, coord.groups())
        if -90 <= lat <= 90 and -180 <= lon <= 180:
            fields['origin']=f'{lat:g},{lon:g}'
            state.pending_question=None
    requested=set(fields.get('required_features') or [])
    preferred=set(fields.get('preferred_features') or [])
    for pattern, feature in [(r'\b(?:ev charging|charging station|charging point|charger)\b','EV_CHARGING'),
                             (r'\bcovered\b','COVERED'),
                             (r'\b(?:accessible|wheelchair accessible)\b','ACCESSIBLE'),
                             (r'\b(?:valet)\b','VALET'),
                             (r'\b(?:fast charging|dc fast|fast charger)\b','FAST_CHARGING'),
                             (r'\b(?:car wash|wash my car)\b','CAR_WASH'),
                             (r'\b(?:secure|security|guarded)\b','SECURITY')]:
        if re.search(pattern,t):
            if re.search(r'\b(?:no|without|do not need|don.t need)\b.{0,20}'+pattern,t):
                requested.discard(feature); preferred.discard(feature)
            elif (re.search(r'\b(?:prefer(?:ably)?|ideally|nice to have|would like|priorit(?:ise|ize))\b[^,.;!?\d₹]{0,35}'+pattern,t)
                  or re.search(pattern+r'.{0,25}\b(?:preferred|optional)\b',t)):
                preferred.add(feature); requested.discard(feature)
            else:
                requested.add(feature); preferred.discard(feature)
    fields['required_features']=sorted(requested)
    fields['preferred_features']=sorted(preferred)

    # Price constraints are stored as integer paise. A maximum budget is a hard
    # filter; a stated range is a ranking preference rather than a promise.
    amount_re=r'(?:₹\s*|rs\.?\s*|inr\s*)([\d,]+(?:\.\d{1,2})?)'
    amounts=[]
    # A price *difference* is not a budget.
    money_text=re.sub(r'\bdifference\b[^.;!?]{0,30}?\d[\d,.]*(?:\s*(?:rupees|rs\b|inr\b))?',' ',t)
    soft=False
    for match in re.finditer(amount_re+r'|\b(\d[\d,]*(?:\.\d{1,2})?)\s*(?:rupees|rs\b|inr\b)',money_text,re.I):
        try:
            value=int((Decimal((match.group(1) or match.group(2)).replace(',',''))*100).quantize(Decimal('1')))
            if 0<=value<=100000000:
                amounts.append(value)
                soft=bool(re.search(r'\b(?:prefer(?:ably)?|ideally)\b[^.;!?\d]{0,25}$',money_text[:match.start()]))
        except (InvalidOperation, ValueError):
            continue
    if len(amounts)>=2 and re.search(r'\b(?:between|from)\b',t):
        fields['preferred_price_min_minor']=min(amounts[-2:])
        fields['preferred_price_max_minor']=max(amounts[-2:])
        fields.pop('max_budget_minor',None)
    elif amounts and soft:
        fields['preferred_price_max_minor']=amounts[-1]
        fields.pop('max_budget_minor',None)
        fields.pop('preferred_price_min_minor',None)
    elif amounts and re.search(r'\b(?:budget|spend|price|cost|under|below|within|upto|up to|at most|maximum|max|less than)\b',t):
        fields['max_budget_minor']=amounts[-1]
        fields.pop('preferred_price_min_minor',None)
        fields.pop('preferred_price_max_minor',None)
    if re.search(r'\b(?:cheapest|lowest (?:possible |total )?(?:price|cost)|least expensive|most affordable|rank (?:them )?by (?:total )?(?:price|cost))\b',t):
        fields['price_preference']='cheapest'
    elif re.search(r'\b(?:closest|nearest|shortest distance)\b',t):
        fields['price_preference']='closest'
    elif re.search(r'\b(?:balanced|best overall|best value)\b',t):
        fields['price_preference']='balanced'

    distance=re.search(r'\b(?:within|maximum|max|up to|no more than)\s*(\d+(?:\.\d+)?)\s*(km|kilometers?|kilometres?|m|meters?|metres?)\b',t)
    if distance:
        value=float(distance.group(1))
        meters=round(value*(1000 if distance.group(2).startswith(('k','km')) else 1))
        if 1<=meters<=50000: fields['max_distance_meters']=meters
    vehicle_text=re.sub(r'\bnot (?:a |an |my |the )?(?:car|sedan|suv|motorcycle|motorbike|scooter)\b|\bcar[ -](?:park(?:ing)?|wash)\b',' ',t)
    for pattern, kind in ((r'\bsuvs?\b','SUV'),(r'\b(?:motorcycles?|motorbikes?)\b','MOTORCYCLE'),
                          (r'\bscooters?\b','SCOOTER'),(r'\b(?:car|sedan)\b','CAR')):
        if re.search(pattern,vehicle_text):
            fields['vehicle_type']=kind
            break
    dur=re.search(r'\b(\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\s*(hours?|hrs?|minutes?|mins?)\b',t)
    if dur:
        numbers={'one':1,'two':2,'three':3,'four':4,'five':5,'six':6,'seven':7,'eight':8,'nine':9,'ten':10}
        minutes=float(numbers.get(dur.group(1),dur.group(1))) * (60 if dur.group(2).startswith(('h',)) else 1)
        if 1 <= minutes <= 10080 and minutes.is_integer():
            fields['duration_minutes']=int(minutes)
            # A duration correction overrides the old derived end.
            fields.pop('end_time',None)
    date = None
    if re.search(r'\btomorrow\b',t):date=(now+dt.timedelta(days=1)).date()
    elif re.search(r'\btoday\b',t):date=now.date()
    else:
        weekday=re.search(r'\b(?:this|next)\s+(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b',t)
        if weekday:
            target=['monday','tuesday','wednesday','thursday','friday','saturday','sunday'].index(weekday.group(1))
            delta=(target-now.weekday())%7 or 7
            if 'next ' in weekday.group(0):delta+=7
            date=(now+dt.timedelta(days=delta)).date()
    if re.search(r'\btomorrow\b',t) and re.search(r'\btoday\b',t):
        date = None
        fields.pop('start_time',None)
        fields.pop('end_time',None)
        old_start = state.date_hint = None
        state.pending_question = 'DATE_REQUIRED'
    if date:
        state.date_hint=date.isoformat()
        if state.pending_question=='DATE_REQUIRED':state.pending_question=None
        # A new date without a time must not retain the previous date's timestamp.
        if old_start:
            old=dt.datetime.fromisoformat(old_start).astimezone(zone)
            if old.date()!=date or re.search(r'\b(morning|afternoon|evening|night)\b',t):
                fields.pop('start_time',None)
                fields.pop('end_time',None)
                state.pending_wall_time=None
                if not re.search(r'\b(morning|afternoon|evening|night)\b',t):
                    state.pending_wall_time=f"{old.hour%12 or 12}:{old.minute:02d} {'am' if old.hour<12 else 'pm'}" 
    time_pattern=r'\b(?:at|around|from|by)?\s*(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b'
    # In "9 AM ... change it to 10:30 AM" the later, corrected time wins.
    time_text=t
    cues=list(re.finditer(_CORRECTION,t))
    if cues and re.search(time_pattern,t[cues[-1].end():]):
        time_text=t[cues[-1].end():]
    tm = re.search(time_pattern,time_text)
    if not tm and date and state.pending_wall_time:
        tm=re.search(time_pattern,state.pending_wall_time)
    if tm:
        state.pending_wall_time=tm.group(0).strip()
    if tm:
        date_str = state.date_hint or (dt.datetime.fromisoformat(old_start).date().isoformat() if old_start else None)
        if date_str:
            hour = int(tm.group(1))%12 + (12 if tm.group(3)=='pm' else 0)
            minute=int(tm.group(2) or 0)
            wall=dt.datetime.combine(dt.date.fromisoformat(date_str),dt.time(hour,minute))
            proposed=wall.replace(tzinfo=zone)
            # Reject nonexistent/ambiguous local times instead of guessing an offset.
            one=proposed.replace(fold=1)
            if proposed.utcoffset()!=one.utcoffset() or proposed.astimezone(dt.timezone.utc).astimezone(zone).replace(tzinfo=None)!=wall:
                fields.pop('start_time',None); fields.pop('end_time',None)
                state.pending_question='AMBIGUOUS_LOCAL_TIME'
            elif proposed <= now:
                fields.pop('start_time',None); fields.pop('end_time',None)
                state.pending_question='PAST_TIME'
            else:
                state.pending_wall_time=None
                state.pending_question=None
                fields['start_time']=proposed.isoformat(timespec='seconds')
                fields.pop('end_time',None)
                # Explicit bounded range: 'tomorrow from 6 PM to 8 PM'.
                end_match=re.search(r'\b(?:to|until)\s+(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)\b',time_text)
                if end_match:
                    end_hour=int(end_match.group(1))%12+(12 if end_match.group(3)=='pm' else 0)
                    end_wall=dt.datetime.combine(dt.date.fromisoformat(date_str),dt.time(end_hour,int(end_match.group(2) or 0)))
                    end_local=end_wall.replace(tzinfo=zone)
                    if end_local.utcoffset()==end_local.replace(fold=1).utcoffset() and end_local>proposed:
                        total=int((end_local.timestamp()-proposed.timestamp())/60)
                        if dur and minutes!=total:
                            fields.pop('duration_minutes',None)
                            state.pending_question='CONFLICTING_DURATION'
                        elif 1<=total<=10080:
                            fields['duration_minutes']=total
                            fields['end_time']=end_local.isoformat(timespec='seconds')
                    else:
                        fields.pop('duration_minutes',None)
                        state.pending_question='INVALID_END'
        else:
            state.pending_question='DATE_REQUIRED'
    if dur and fields.get('duration_minutes') and state.pending_question in {'CONFLICTING_DURATION','INVALID_END'} and not re.search(r'\bto\s+\d',t):
        state.pending_question=None
    if fields.get('start_time') and fields.get('duration_minutes') and state.pending_question!='AMBIGUOUS_LOCAL_TIME':
        start=dt.datetime.fromisoformat(fields['start_time'])
        fields['end_time']=(start.astimezone(dt.timezone.utc)+dt.timedelta(minutes=fields['duration_minutes'])).astimezone(zone).isoformat(timespec='seconds')
    # Relative changes modify an established value; they are never an absolute duration.
    if start_delta and fields.get('start_time') and state.pending_question is None:
        moved=(dt.datetime.fromisoformat(fields['start_time']).astimezone(dt.timezone.utc)
               +dt.timedelta(minutes=start_delta)).astimezone(zone)
        if moved<=now:
            fields.pop('start_time',None);fields.pop('end_time',None);state.pending_question='PAST_TIME'
        else:
            fields['start_time']=moved.isoformat(timespec='seconds')
    if duration_delta and fields.get('duration_minutes'):
        total=fields['duration_minutes']+duration_delta
        if 1<=total<=10080:
            fields['duration_minutes']=total
    if (start_delta or duration_delta) and fields.get('start_time') and fields.get('duration_minutes'):
        fields['end_time']=(dt.datetime.fromisoformat(fields['start_time']).astimezone(dt.timezone.utc)
                            +dt.timedelta(minutes=fields['duration_minutes'])).astimezone(zone).isoformat(timespec='seconds')
    if before['vehicle_type'] != fields.get('vehicle_type'):
        fields.pop('vehicle_id',None)
    state.slots=SlotValues.model_validate(fields)
    if any(before[k]!=fields.get(k) for k in before):
        state.facilities=[];state.available_slots=[];state.selected_facility=None;state.selected_slot=None
        state.recommended_facility=None
        state.slots.parking_id=None;state.slots.slot_code=None
        state.pending_action=None
        state.status='COLLECTING_INFORMATION'


def selected_facility_question(state):
    # A selected registered facility replaces the need for a search origin.
    copy=state.model_copy(deep=True)
    copy.slots.origin=copy.slots.origin or 'selected facility'
    return missing_question(copy)


def missing_question(state):
    s=state.slots
    if state.pending_question=='CONFLICTING_DURATION':return 'The times and duration disagree. How long should I use from that arrival time?'
    if state.pending_question=='INVALID_END':return 'The departure must follow arrival at a valid local time. How long will you stay?'
    if state.pending_question=='LOCATION_PERMISSION':return 'Would you like to share your current location? Select “Use my location” to grant browser permission, or enter supported coordinates.'
    if state.pending_question=='AMBIGUOUS_LOCAL_TIME':return 'That local time is ambiguous or unavailable because of a clock change. Please give a different time with its timezone.'
    if state.pending_question=='PAST_TIME':return 'That arrival time has already passed. What future time would you prefer?'
    if state.pending_question=='FACILITY_LOCAL_TIME':return 'What date and time should I use in '+state.facility_timezone+' for your booking?'
    if state.pending_question=='DATE_REQUIRED':return 'Which day should I use with that time—today, tomorrow, or another date?'
    if not s.origin:return 'Which area should I search in? I can use the demo area Hyderabad, coordinates, or your location with permission.'
    if not s.start_time and state.date_hint:
        return 'What time would you like to arrive on that day?'
    if not s.start_time:
        return 'What day and exact time would you like to arrive? For example, “tomorrow at 6 PM”.'
    if not s.end_time:return 'How long will you need parking? For example, “two hours”.'
    if not s.vehicle_type:return 'What type of vehicle will you park—car, SUV, motorcycle, or another supported type?'
    return None


def _safe_facility(f):
    return {k:v for k,v in f.items() if k in {'parking_id','name','address','health_status','availability','price_estimate','distance_meters','supported_features','feature_codes','vehicle_type_codes','timezone','recommendation'}}


def _card_slots(slots):
    return [{'kind':'slot','id':s.get('slot_code'),'title':s.get('slot_code','Slot'),
             'detail':('₹'+str(s['estimated_amount'])+' · ' if isinstance(s.get('estimated_amount'),(int,float)) else '')+str(s.get('operational_status','Available')),
             'data':{k:s.get(k) for k in ('features','estimated_amount') if k in s}}
            for s in slots if isinstance(s,dict) and isinstance(s.get('slot_code'),str)][:20]


def _card_facilities(rows):
    cards=[]
    for f in rows[:20]:
        cost=f.get('price_estimate') or {}
        minor=cost.get('estimated_total_minor')
        price=('₹'+str(minor/100)) if isinstance(minor,(int,float)) else 'Price unavailable'
        cards.append({'kind':'facility','id':f['parking_id'],'title':f.get('name') or f['parking_id'],
                      'detail':((f.get('recommendation') or {}).get('reason') or (price+' · '+str((f.get('availability') or {}).get('status','Unknown'))))})
    return cards


def inventory_view(dbconn,user,state,facility,prepare):
    pid=facility['parking_id']
    evidence=traced_prepare(dbconn,user,state,'facility_inventory',{'parking_id':pid},prepare)['result']
    state.selected_facility=pid
    # Later details ("tomorrow at 4 pm") apply to the facility being viewed.
    state.directory_selection=pid
    state.slots.parking_id=pid
    state.intent='search_parking'
    state.directory_listed=False
    state.current_snapshot=False
    state.status='INVENTORY'
    slots=evidence['slots']
    floors={str(row.get('floor') or 'Unspecified') for row in slots}
    zones={(str(row.get('floor') or 'Unspecified'),str(row.get('zone') or 'Unspecified')) for row in slots}
    answer=(f"{facility['name']} lists {len(slots)} spaces across {len(floors)} floor levels "
            f"and {len(zones)} zones. This is inventory; checking a stay requires a time and vehicle.")
    cards=[{'kind':'slot','id':r['slot_code'],'title':r['slot_code'],
            'detail':f"{r.get('floor','')} · {r.get('zone','')} · {r.get('operational_status','')}",
            'data':{k:r[k] for k in ('floor','zone','features','vehicle_type') if k in r}}
           for r in slots[:80] if r.get('slot_code')]
    return answer,cards


def snapshot_view(dbconn,user,state,facility,prepare):
    if not state.slots.vehicle_type:
        state.status='CURRENT_NEEDS_VEHICLE'
        return 'Sure. What vehicle should I check for?', []
    zone=ZoneInfo(facility.get('timezone') or state.facility_timezone)
    now=dt.datetime.now(zone)
    args={'parking_id':facility['parking_id'],'start_time':now.isoformat(),
          'end_time':(now+dt.timedelta(minutes=1)).isoformat(),'vehicle_type':state.slots.vehicle_type}
    features=','.join(state.slots.required_features)
    if features:args['features']=features
    tool='get_available_slots_filtered' if features else 'get_available_slots'
    result=traced_prepare(dbconn,user,state,tool,args,prepare)['result']
    state.available_slots=result.get('slots',[])[:80]
    state.status='CURRENT_AVAILABILITY'
    state.current_snapshot=False
    return (f"I checked {facility['name']} for your {state.slots.vehicle_type.lower()}. "
            f"{len(state.available_slots)} compatible spaces are available in the next minute. "
            "A future booking needs its own time and duration."), _card_slots(state.available_slots)


def traced_prepare(dbconn, user, state, tool, args, prepare, required_features=None):
    """Admin-observable handoff to the existing specialist and Safety-bound executor."""
    run_id=start(dbconn,user,tool)
    record(dbconn,run_id,'conversation','CONVERSATION_HANDOFF',
           {'conversation_id':state.conversation_id,'tool':tool},parent=None)
    try:
        if required_features is not None:
            # Preserve mandatory slot constraints through the final authoritative
            # PMS recheck and the durable approval record (not only discovery).
            def feature_bound_prepare(actor, chosen_tool, chosen_args, run_id=None):
                return prepare(actor, chosen_tool, chosen_args,
                               required_features=list(required_features), run_id=run_id)
            selected_prepare=feature_bound_prepare
        else:
            selected_prepare=prepare
        outcome=dispatch(dbconn,run_id,TO_AGENT[tool],tool,args,selected_prepare,user,parent='conversation',conversation_id=state.conversation_id)
    except Exception:
        finish(dbconn,run_id,'FAILED',tool)
        raise
    finish(dbconn,run_id,'WAITING_FOR_USER' if outcome['status']=='AWAITING_CONFIRMATION' else 'COMPLETED',tool)
    return outcome


def adaptive_hold_preview(dbconn, user, state, prepare):
    """Ask the adaptive Supervisor to prepare a hold, retaining customer approval."""
    from .orchestration.contracts import TaskRequest
    from .orchestration.gateway_tools import adaptive_booking_proposal
    run_id = start(dbconn, user, 'adaptive_booking_proposal')
    request = TaskRequest(
        intent='book', facility_id=state.selected_facility,
        vehicle_type=state.slots.vehicle_type or 'CAR',
        start_time=state.slots.start_time or '', end_time=state.slots.end_time or '',
        features=tuple(state.slots.required_features),
        preferred_features=tuple(state.slots.preferred_features),
        budget_minor=state.slots.max_budget_minor,
        preferred_price_min_minor=state.slots.preferred_price_min_minor,
        preferred_price_max_minor=state.slots.preferred_price_max_minor,
        max_distance_meters=state.slots.max_distance_meters,
        preference=state.slots.price_preference,
        vehicle_id=state.slots.vehicle_id, slot_code=state.selected_slot,
    )
    record(dbconn, run_id, 'supervisor', 'ADAPTIVE_BOOKING_PROPOSAL_STARTED', {
        'facility_id': state.selected_facility, 'slot_code': state.selected_slot,
        'has_budget_limit': state.slots.max_budget_minor is not None,
    })
    try:
        outcome = adaptive_booking_proposal(user, run_id, prepare, request)
        details = outcome.get('orchestration', {})
        record(dbconn, run_id, 'supervisor', 'ADAPTIVE_BOOKING_PROPOSAL_RESULT', {
            'status': outcome.get('status'), 'reason': outcome.get('reason'),
            'counts': details.get('counts', {}),
        }, 'OK' if outcome.get('status') == 'AWAITING_APPROVAL' else 'FAILED')
        if outcome.get('status') != 'AWAITING_APPROVAL':
            reason = outcome.get('reason')
            if reason == 'SELECTED_SLOT_UNAVAILABLE':
                raise HTTPException(409, 'That slot is no longer available. Refresh the slot list and choose again.')
            if reason == 'OVER_BUDGET':
                raise HTTPException(409, 'No slot in this facility satisfies your maximum budget.')
            raise HTTPException(503, 'The adaptive Supervisor could not prepare a verified booking proposal. No booking was committed.')
        proposal = outcome['proposal']
        finish(dbconn, run_id, 'WAITING_FOR_USER', 'adaptive_booking_proposal')
        return {
            'status': 'AWAITING_CONFIRMATION', 'tool': 'create_hold',
            'receipt': proposal['receipt'], 'preview': proposal['preview'],
            'expires_in_seconds': proposal.get('expires_in_seconds', 120),
        }
    except Exception:
        finish(dbconn, run_id, 'FAILED', 'adaptive_booking_proposal')
        raise


def trace_question(dbconn,user,state,question):
    run_id=start(dbconn,user,'clarification')
    record(dbconn,run_id,'conversation','WAITING_FOR_USER',
           {'conversation_id':state.conversation_id,'question_type':state.pending_question or 'missing_field'},
           status='WAITING_FOR_USER')
    finish(dbconn,run_id,'WAITING_FOR_USER','clarification')

def process(dbconn,user,session_hash,text,action,value,prepare,pms_call,*,display_text=None,search_from_facts=False):
    """One bounded turn under an in-process session lock; SQL writes remain transactional."""
    with locked(session_hash):
        state=load(dbconn,session_hash,user['id'])
        if action=='new':
            if state.pending_receipt_hash:
                with dbconn() as db:
                    db.execute('UPDATE approvals SET state=? WHERE receipt=? AND user_id=? AND state=?',
                               ('REJECTED',state.pending_receipt_hash,user['id'],'READY'))
            state=new_state();save(dbconn,session_hash,user['id'],state)
            return view(state,'New conversation started.')
        if action=='discard_pending':
            if state.pending_receipt_hash:
                with dbconn() as db:
                    db.execute('UPDATE approvals SET state=? WHERE receipt=? AND user_id=? AND state=?',
                               ('REJECTED',state.pending_receipt_hash,user['id'],'READY'))
            state.pending_action=None;state.pending_receipt_hash=None
            state.status='SLOTS_AVAILABLE' if state.available_slots else 'COLLECTING_INFORMATION'
            message='Pending action discarded; no booking or payment was changed.'
            append(state,'assistant',message);save(dbconn,session_hash,user['id'],state)
            return view(state,message)
        if action not in {'message','share_location','select_facility','select_slot','select_vehicle','pay_booking'}:
            raise HTTPException(422,'Unsupported conversation action')
        if state.pending_action:
            if action!='message':raise HTTPException(409,'Confirm or discard the pending action first')
            append(state,'user',text[:1500])
            phrase={'create_hold':'confirm hold','confirm_booking':'confirm payment','cancel_booking':'confirm cancellation'}.get(state.pending_action,'confirm')
            reminder='Your review is still pending. After reviewing the terms, give explicit confirmation by saying or typing “'+phrase+'”, or choose Not now.'
            append(state,'assistant',reminder);save(dbconn,session_hash,user['id'],state)
            return view(state,reminder)
        if action=='message':
            if not isinstance(text,str) or not text.strip() or len(text)>2000:
                raise HTTPException(422,'Message must contain 1–2000 characters')
            append(state,'user',display_text or text)
            # Social turns must not become stale parking intents or trigger model
            # schema failures. Exact-match only: "Hi, find parking" is NOT a greeting.
            social=re.fullmatch(r'\s*(hi+|hello|hey|good morning|good afternoon|good evening|namaste|thanks|thank you|thankyou|okay|ok|cool)(?:[, ]+lara)?[!.,? ]*',text,flags=re.I)
            if social:
                greeting=social.group(1).casefold()
                if greeting in {'thanks','thank you','thankyou','okay','ok','cool'}:
                    answer='You’re welcome. I can continue helping with your parking request whenever you’re ready.'
                else:
                    answer='Hey, I’m Lara. How can I help?'
                append(state,'assistant',answer)
                save(dbconn,session_hash,user['id'],state)
                return view(state,answer)
            # Directory and inventory are independent read objectives. They do
            # not require a trip interval or a vehicle.
            from .facility_directory import is_directory_request, match
            directory_text=re.sub(r"^\s*(?:hi|hey|hello)\s+lara\s*[,!.:]?\s*", "", text, flags=re.I)
            listing=is_directory_request(directory_text)
            # "list the parking slots available" names no facility or time: offer the directory.
            listing=listing or bool(re.fullmatch(
                r"(?:please )?(?:(?:can|could) you )?(?:list|show|see|view)(?: me)?"
                r"(?: the| all| all the)? (?:available )?parking (?:slots|spaces)(?: available)?[?.! ]*",
                directory_text.strip(), re.I))
            inventory=bool(re.search(r"\b(?:show|see|view|inspect|list)\b.{0,35}\b(?:spaces|slots|inventory|layout|floors)\b", directory_text, re.I)
                           and not re.search(r"\b(?:tomorrow|today|right now|available|availability|for \d|at \d)\b", directory_text, re.I))
            if state.directory_listed and not inventory and not listing:
                from .facility_directory import match
                if match(directory_text, state.facilities) and not re.search(
                    r'\b(?:book|reserve|hold|tomorrow|today|available|availability)\b', directory_text, re.I):
                    inventory=True
            if state.facilities and not state.directory_listed and re.search(
                r'\b(?:first|second|third|1st|2nd|3rd|closest|cheapest|that one|other one)\b',directory_text,re.I):
                inventory=False
            current_request=bool(re.search(r'\b(?:available|availability|free)\b',directory_text,re.I)
                and re.search(r'\b(?:right now|now|currently|at the moment)\b',directory_text,re.I))
            if current_request:
                directory=traced_prepare(dbconn,user,state,'list_facilities',{},prepare)['result']['facilities']
                matches=match(directory_text,directory)
                if len(matches)!=1:
                    answer='Which registered facility should I check?'
                    append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                    return view(state,answer,_card_facilities(directory))
                candidate=state.model_copy(deep=True)
                explicit_updates(text,candidate)
                state.slots.vehicle_type=candidate.slots.vehicle_type
                state.slots.required_features=candidate.slots.required_features
                state.facilities=[_safe_facility(matches[0])]
                state.selected_facility=matches[0]['parking_id']
                state.current_snapshot=True
                answer,cards=snapshot_view(dbconn,user,state,matches[0],prepare)
                append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                return view(state,answer,cards,mode='current_pms_read')
            if state.current_snapshot and state.status=='CURRENT_NEEDS_VEHICLE':
                candidate=state.model_copy(deep=True)
                candidate.slots.vehicle_type=None
                explicit_updates(text,candidate)
                if candidate.slots.vehicle_type:
                    state.slots.vehicle_type=candidate.slots.vehicle_type
                    facility=next((r for r in state.facilities if r['parking_id']==state.selected_facility),None)
                    if facility:
                        answer,cards=snapshot_view(dbconn,user,state,facility,prepare)
                        append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                        return view(state,answer,cards,mode='current_pms_read')
            if listing or inventory:
                directory=traced_prepare(dbconn,user,state,'list_facilities',{},prepare)['result']['facilities']
                state.facilities=[_safe_facility(row) for row in directory[:20]]
                state.directory_listed=True
                state.available_slots=[];state.selected_facility=None;state.recommended_facility=None
                state.selected_slot=None;state.directory_selection=None
                state.status='AWAITING_SELECTION'
                matches=match(directory_text,directory) if inventory else []
                if len(matches)==1:
                    pid=matches[0]['parking_id']
                    answer,cards=inventory_view(dbconn,user,state,matches[0],prepare)
                else:
                    answer=(f"I found {len(directory)} registered facilities. Select one to inspect its layout."
                            if directory else "There are no active facilities in the Network directory.")
                    cards=_card_facilities(state.facilities)
                append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                return view(state,answer,cards,mode='directory_read')
            # Ordinal selection is scoped to the currently displayed cards. Do not
            # interpret a correction or negated request as a selection.
            low=text.lower().strip()
            if re.fullmatch(r"(?:show|check|list)(?: me)?(?: my)? (?:support )?(?:cases|tickets|complaints)[.?! ]*",low):
                from .support_api import customer_case_summary
                from .agent_platform.gateway import enabled,specialist
                def read_own():
                    # The support specialist receives only a customer-scoped
                    # aggregate; case messages and identifiers never enter its context.
                    return customer_case_summary(user['id'])
                run=start(dbconn,user,text)
                try:
                    summary=specialist(user,run,'support_summary',read_own,state.conversation_id) if enabled() else read_own()
                    finish(dbconn,run,'COMPLETED','support_summary')
                except Exception:
                    finish(dbconn,run,'FAILED','support_summary')
                    raise
                statuses = summary.get('by_status') or {}
                open_count = int(statuses.get('OPEN', 0))
                in_progress = int(statuses.get('IN_PROGRESS', 0))
                resolved = int(statuses.get('RESOLVED', 0))
                answer=(f"You have {summary['count']} support cases: {open_count} open, "
                        f"{in_progress} in progress and {resolved} resolved. "
                        "Open Support for case updates or to send a message.")
                append(state,'assistant',answer)
                save(dbconn,session_hash,user['id'],state)
                return view(state,answer)
            if state.booking_id and not state.payment_completed and re.fullmatch(r"(?:please )?(?:pay|review payment|pay for (?:my |the )?booking|proceed to payment)[.! ]*",low):
                action='pay_booking'
            low=re.sub(r'^show (?:me )?(?:available )?slots (?:at|for|in) ','',low)
            from .spoken_selection import match_selection, rank_reference, ranked_matches
            if (state.status=='SLOTS_AVAILABLE' and state.available_slots and
                re.search(r'\b(?:say|read|repeat|list|spell)\b',text,re.I) and
                re.search(r'\b(?:slot|slots|code|codes|only)\b',text,re.I)):
                codes=[str(row['slot_code']) for row in state.available_slots if isinstance(row.get('slot_code'),str)]
                answer=('The available slot is '+codes[0]+'. Would you like me to prepare its hold?'
                        if len(codes)==1 else 'The available slots are '+', '.join(codes[:5])+'. Which would you like?')
                state.single_slot_offer=codes[0] if len(codes)==1 else None
                append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                return view(state,answer)
            reference = rank_reference(text)
            if reference and state.facilities:
                winners = ranked_matches(state.facilities, reference[1])
                kind = 'distance' if reference[1] in {'closest', 'nearest'} else 'price estimate'
                if not winners:
                    answer = f'I don’t have comparable {kind} data for these options.'
                elif len(winners) > 1:
                    names = ', '.join(row.get('name') or 'an unnamed facility' for row in winners)
                    answer = f'These options tie on {kind}: {names}. Which would you like?'
                elif text.strip().casefold().startswith('which'):
                    row = winners[0]
                    answer = f"{row['name']} has the shortest reported distance." if kind == 'distance' else (
                        f"{row['name']} has the lowest current estimate for your stay."
                    )
                else:
                    answer = None
                if answer:
                    append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                    return view(state,answer)
            selection=match_selection(text,state.status,state.facilities,state.available_slots)
            if (not selection and state.status=='SLOTS_AVAILABLE' and state.single_slot_offer
                    and len(state.available_slots)==1 and state.available_slots[0].get('slot_code')==state.single_slot_offer
                    and re.fullmatch(r'(?:yes|yes please|please do|prepare (?:the |its )?hold)[.! ]*',text.strip(),re.I)):
                selection=('select_slot',state.single_slot_offer)
            if selection:
                action,value=selection
            ordinal=re.fullmatch(r'(?:please\s+)?(?:(?:take|choose|select|book|show)\s+)?(?:the\s+)?(first|1st|second|2nd|third|3rd)(?:\s+(?:slot|one|facility|option))?[.! ]*',low)
            if ordinal:
                index={'first':0,'1st':0,'second':1,'2nd':1,'third':2,'3rd':2}[ordinal.group(1)]
                if state.status=='SLOTS_AVAILABLE' and index<len(state.available_slots) and 'facility' not in low:
                    action='select_slot';value=state.available_slots[index]['slot_code']
                elif state.status=='AWAITING_SELECTION' and index<len(state.facilities) and 'slot' not in low:
                    action='select_facility';value=state.facilities[index]['parking_id']
            elif state.status=='SLOTS_AVAILABLE' and (match:=re.fullmatch(r'(?:please\s+)?(?:(?:i[\x27’]ll |i will )?take|choose|select|book)\s+(?:slot\s+)?([A-Za-z]\d{2,4})[.! ]*',text.strip(),re.I)):
                action='select_slot';value=match.group(1).upper()
        if action=='share_location':
            if not isinstance(value,str) or not re.fullmatch(r'-?\d{1,2}(?:\.\d{1,7})?,-?\d{1,3}(?:\.\d{1,7})?',value):
                raise HTTPException(422,'Location must be browser-supplied coordinates')
            lat,lon=map(float,value.split(','))
            if not (-90<=lat<=90 and -180<=lon<=180):raise HTTPException(422,'Invalid coordinates')
            state.slots.origin=value;state.pending_question=None
            append(state,'user','Shared current location with browser permission')
        if action=='pay_booking':
            if not state.booking_id or not state.slots.hold_id:
                raise HTTPException(409,'No held booking in this conversation')
            payload={'hold_id':state.slots.hold_id,'payment_reference':PAYMENT_REVIEW_MARKER}
            outcome=traced_prepare(dbconn,user,state,'confirm_booking',payload,prepare)
            from .main import digest
            state.pending_action='confirm_booking';state.pending_receipt_hash=digest(outcome['receipt'])
            state.status='AWAITING_CONFIRMATION'
            answer='Your hold is ready for payment review. Review the amount and terms, then explicitly confirm payment to continue.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,confirmation={'receipt':outcome['receipt'],'preview':outcome['preview'],'tool':'confirm_booking'})
        if action=='select_vehicle':
            from .main import _primary_vehicle
            v=_primary_vehicle(user,value)
            state.slots.vehicle_id=v['vehicle_id'];state.slots.vehicle_type=v['vehicle_type']
            append(state,'user','Selected registered vehicle '+v['plate_number'])
        if action=='select_facility':
            if not any(f.get('parking_id')==value for f in state.facilities):
                raise HTTPException(422,'Select a facility from this conversation’s verified discovery results')
            if state.directory_listed:
                facility=next(f for f in state.facilities if f['parking_id']==value)
                answer,cards=inventory_view(dbconn,user,state,facility,prepare)
                append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                return view(state,answer,cards,mode='directory_read')
            # The PMS facility record is authoritative for local time interpretation.
            facility=pms_call(user,'GET','/facility',parking_id=value)
            facility_zone=facility.get('timezone') or 'Asia/Kolkata'
            try: ZoneInfo(facility_zone)
            except (ValueError,KeyError): raise HTTPException(502,'PMS facility has invalid timezone')
            state.selected_facility=value;state.slots.parking_id=value
            if state.directory_listed:
                state.directory_selection=value
                state.directory_listed=False
            if action != 'select_facility' or not text:
                append(state,'user','Show me spaces at '+(facility.get('name') or 'this facility'))
            if facility_zone!=state.facility_timezone:
                state.facility_timezone=facility_zone
                state.slots.start_time=None;state.slots.end_time=None
                state.status='COLLECTING_INFORMATION';state.pending_question='FACILITY_LOCAL_TIME'
                question='This facility uses '+facility_zone+'. What local date and arrival time should I use there?'
                append(state,'assistant',question);save(dbconn,session_hash,user['id'],state)
                return view(state,question)
            if state.directory_selection:
                question=selected_facility_question(state)
                if question:
                    state.status='COLLECTING_INFORMATION'
                    append(state,'assistant',question);save(dbconn,session_hash,user['id'],state)
                    return view(state,question)
        continuation_field=None
        explicit_discovery_correction=False
        if action in {'message','share_location','select_vehicle'}:
            if action=='message':
                before=state.slots.model_dump(exclude_none=True)
                previous_question=missing_question(state)
                # Apply a relative change once, against the pre-turn state.
                if not (display_text and relative_adjustments(display_text)[1:] != (0,0)):
                    explicit_updates(text,state)
                if display_text and display_text != text:
                    explicit_updates(display_text,state)
                if state.directory_selection:
                    state.selected_facility=state.directory_selection
                    state.slots.parking_id=state.directory_selection
                after=state.slots.model_dump(exclude_none=True)
                explicit_discovery_correction=(state.intent=='search_parking' and before.get('duration_minutes')!=after.get('duration_minutes') and bool(re.fullmatch(r'(?:actually[, ]+)?(?:(?:change it to|make it|for)\s+)?(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten)\s+(?:hours?|hrs?|minutes?|mins?)(?:\s+and\s+(?:choose|find)\s+a\s+cheaper\s+one)?[.! ]*',text.strip(),re.I)))
                # Only the field answered by this turn, not a stale intent hint,
                # can justify continuing a previously incomplete workflow.
                if previous_question and before != after:
                    for field in ('origin','start_time','end_time','duration_minutes','vehicle_type'):
                        if before.get(field)!=after.get(field) and after.get(field):
                            continuation_field=field
                    if ('vehicle' in previous_question.lower() and before.get('vehicle_type')!=after.get('vehicle_type')):
                        continuation_field='vehicle_type'
                    elif ('how long' in previous_question.lower() and before.get('duration_minutes')!=after.get('duration_minutes')):
                        continuation_field='duration_minutes'
                    elif ('time' in previous_question.lower() and before.get('start_time')!=after.get('start_time')):
                        continuation_field='start_time'
            question=(selected_facility_question(state) if state.directory_selection else missing_question(state))
            if state.directory_selection and not question and action in {'message','select_vehicle'}:
                # The user supplied the remaining details for the selected facility.
                action='selected_directory_ready'
            if question and state.intent=='search_parking' and (search_from_facts or not state.facilities or state.directory_selection):
                state.status='COLLECTING_INFORMATION'
                append(state,'assistant',question)
                # Ask only for the missing field. A planning-contract failure does not
                # establish that the model endpoint is unavailable.
                from .conversation_language import phrase_question
                if not search_from_facts:
                    question=phrase_question(question,state.messages[:-1])
                state.messages[-1].content=question
                trace_question(dbconn,user,state,question)
                save(dbconn,session_hash,user['id'],state)
                return view(state,question)
            if state.facilities and state.selected_facility and state.status in {'AWAITING_SELECTION','SLOTS_AVAILABLE'}:
                # Don't search again just because a follow-up didn't contain an intent keyword.
                pass
        if action=='select_slot':
            from .main import _primary_vehicle
            if not state.selected_facility or not any(x.get('slot_code')==value for x in state.available_slots):
                raise HTTPException(422,'Select an available slot from PMS results')
            limit=state.slots.max_budget_minor
            if limit is not None:
                amount=next((x.get('estimated_amount') for x in state.available_slots if x.get('slot_code')==value),None)
                if type(amount) not in (int,float) or round(amount*100)>limit:
                    answer=(f'I did not prepare a hold: I can’t confirm that {value} is within your ₹{limit/100:g} budget. '
                            'Choose another space or tell me a new budget.')
                    append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                    return view(state,answer)
            state.selected_slot=value;state.slots.slot_code=value
            if not state.slots.vehicle_id:
                vehicles=pms_call(user,'GET','/vehicles').get('vehicles',[])
                suitable=[v for v in vehicles if v['vehicle_type']==state.slots.vehicle_type]
                if len(suitable)==1:
                    state.slots.vehicle_id=suitable[0]['vehicle_id']
                elif suitable:
                    state.status='COLLECTING_INFORMATION'
                    answer='Which of your registered vehicles should I use?'
                    append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                    return view(state,answer,[{'kind':'vehicle','id':v['vehicle_id'],'title':v['plate_number'],'detail':v['vehicle_type']} for v in suitable])
                else:
                    answer='Please register a matching vehicle in My Vehicles before booking.'
                    append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                    return view(state,answer)
            _primary_vehicle(user,state.slots.vehicle_id)
            proposal={'parking_id':state.selected_facility,'slot_code':value,'start_time':state.slots.start_time,
                      'end_time':state.slots.end_time,'vehicle_id':state.slots.vehicle_id}
            # The adaptive Supervisor prepares the hold proposal when enabled.
            # It still cannot commit: the signed receipt is reviewed by the
            # customer and consumed only by the existing confirmation endpoint.
            import os
            if os.getenv('PARKFLOW_ORCHESTRATOR') == 'adaptive':
                outcome=adaptive_hold_preview(dbconn,user,state,prepare)
            else:
                outcome=traced_prepare(dbconn,user,state,'create_hold',proposal,prepare,
                                       required_features=state.slots.required_features)
            state.pending_action='create_hold';state.status='AWAITING_CONFIRMATION'
            from .main import digest
            state.pending_receipt_hash=digest(outcome['receipt'])
            answer='I’ve checked '+value+' with the parking system. Please review the hold terms, then say or type “confirm hold” to approve.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,confirmation={'receipt':outcome['receipt'],'preview':outcome['preview'],'tool':'create_hold'})
        if action=='select_vehicle' and state.selected_slot and state.selected_facility:
            return process_select_vehicle_retry(dbconn,user,session_hash,state,prepare)
        if action in {'select_facility','selected_directory_ready'} or (state.selected_facility and state.status=='SLOTS_AVAILABLE' and action=='message' and 'slot' in text.lower()):
            slot_args={'parking_id':state.selected_facility,'start_time':state.slots.start_time,
                       'end_time':state.slots.end_time,'vehicle_type':state.slots.vehicle_type,
                       'required_features':list(state.slots.required_features)}
            # The registered Supervisor builds the typed read-only plan; Safety
            # and the trusted executor remain separate even for card clicks.
            features=','.join(slot_args.pop('required_features'))
            if features:slot_args['features']=features
            tool='get_available_slots_filtered' if features else 'get_available_slots'
            outcome=traced_prepare(dbconn,user,state,tool,slot_args,prepare)
            rows=outcome['result'].get('slots',[])
            state.available_slots=[dict(x) for x in rows if isinstance(x,dict)][:80]
            state.status='SLOTS_AVAILABLE'
            state.single_slot_offer=rows[0].get('slot_code') if len(rows)==1 else None
            name = next((item.get('name') for item in state.facilities
                         if item.get('parking_id') == state.selected_facility), None) or 'that facility'
            codes=[str(row['slot_code']) for row in rows if isinstance(row.get('slot_code'),str)]
            if len(codes)==1:
                answer=f"The only compatible slot at {name} is {codes[0]}. Would you like me to prepare its hold?"
            elif codes:
                answer=f"I found {len(codes)} compatible slots at {name}: "+", ".join(codes[:5])+". Which would you like?"
                if len(codes)>5:answer+=' You can also see the remaining options in the cards.'
            else:
                answer=f"No compatible slots are available at {name} for that interval. Would you like to try another facility or time?" 
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,_card_slots(state.available_slots))
        if state.facilities and action=='message' and re.search(r'\b(cheapest|lowest price|least expensive)\b',text,re.I):
            priced=[]
            for facility in state.facilities:
                price=(facility.get('price_estimate') or {}).get('estimated_total_minor')
                if isinstance(price,(int,float)) and price>=0:
                    priced.append((price,facility))
            if priced:
                priced.sort(key=lambda item:item[0])
                cheapest=priced[0][1]
                state.facilities=[f for _,f in priced]+[f for f in state.facilities if f not in [x[1] for x in priced]]
                answer=('Based on Parking Network estimates, '+(cheapest.get('name') or cheapest['parking_id'])+
                        ' has the lowest currently reported estimate. PMS will verify the final booking price.')
            else:
                answer='The Network has not returned comparable verified prices. Please select a facility to check its PMS slots.'
            state.status='AWAITING_SELECTION'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,_card_facilities(state.facilities))
        if state.status=='SLOTS_AVAILABLE' and action=='message' and state.available_slots and not state.directory_selection:
            codes=[str(row['slot_code']) for row in state.available_slots if isinstance(row.get('slot_code'),str)]
            if len(codes)==1:
                answer='The available slot is '+codes[0]+'. Would you like me to prepare its hold?'
                state.single_slot_offer=codes[0]
            else:
                answer='The available slots are '+', '.join(codes[:5])+'. Please choose one by code or number.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer)
        if state.facilities and action=='message':
            state.status='AWAITING_SELECTION'
            answer='Choose a facility below to check its current slots, or tell me what you would like to change.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,_card_facilities(state.facilities))
        # Never discard a mandatory constraint that Network/PMS cannot jointly enforce.
        # A model response cannot override this validation.
        unsupported=sorted(set(state.slots.required_features)-{'EV_CHARGING','COVERED','ACCESSIBLE'})
        if unsupported and state.intent=='search_parking':
            state.status='COLLECTING_INFORMATION'
            answer='I cannot guarantee '+', '.join(unsupported)+' across Network and PMS slots. Please remove that requirement or choose covered, accessible, or EV charging.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,[])
        # The Supervisor supplies a structured proposal, and run_message invokes the
        # existing Safety Layer + trusted execution boundary on validated read tools.
        context=state.slots.model_dump(exclude_none=True)
        prior=[{'role':m.role,'content':m.content} for m in state.messages[-9:-1]]
        fallback_used=False
        def planner(message,ctx):
            nonlocal fallback_used
            if search_from_facts:
                from .validated_reads import search_proposal
                return search_proposal(ctx)
            try:
                proposal=services.plan(message,ctx,history=prior,intent_hint=state.intent,pending_field=continuation_field)
            except HTTPException as exc:
                if exc.status_code!=503:raise
                proposal={'status':'REJECTED_INVALID_MODEL_OUTPUT'}
            if (services.MODE == 'deterministic_test' and explicit_discovery_correction
                and not missing_question(state) and proposal.get('status') in
                {'NEEDS_CLARIFICATION','REJECTED_INVALID_MODEL_OUTPUT'}):
                from .validated_reads import search_proposal
                return search_proposal(ctx)
            return proposal
        from .main import ranked_discovery
        try:
            result=run_message(dbconn,user,text or 'find parking',context,planner,prepare,recommend=ranked_discovery,conversation_id=state.conversation_id)
        except HTTPException as exc:
            from .agent_platform.gateway import enabled
            if not enabled():
                raise
            if exc.status_code == 422:
                state.status='COLLECTING_INFORMATION';state.facilities=[];state.available_slots=[]
                answer=str(exc.detail)
                append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
                return view(state,answer)
            if exc.status_code not in {502,503}:
                raise
            state.status='COLLECTING_INFORMATION';state.facilities=[];state.available_slots=[]
            answer='The independent assistant workers could not complete this request. Your conversation details are saved. No reservation was changed; try again or use Find Parking directly.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer,mode='agent_unavailable')
        if result.get('plan',{}).get('status') in {'REJECTED_INVALID_MODEL_OUTPUT','REJECTED_INVALID_INPUT'}:
            answer='Lara’s live reasoning could not complete this request. You can retry or use Find Parking and My Bookings. No action was taken.'
            append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
            return view(state,answer)
        if result.get('plan',{}).get('slots'):
            derived=result['plan']['slots']
            original=state.slots.model_dump(exclude_none=True)
            for key,val in derived.items():
                if val is not None and val!='' and val!=[] and key not in original:
                    original[key]=val
            state.slots=SlotValues.model_validate(original)
        actions=result.get('actions',[])
        if actions and actions[0].get('tool') in {'search_parking','search_parking_filtered'} and actions[0].get('status')=='EXECUTED':
            rows=[_safe_facility(x) for x in actions[0]['result'].get('results',[]) if isinstance(x,dict) and x.get('parking_id')]
            if explicit_discovery_correction and 'cheaper' in text.casefold():
                def estimate(row):
                    price=row.get('price_estimate') or {};amount=price.get('estimated_total_minor')
                    return amount if type(amount) is int and amount>=0 and price.get('freshness')=='FRESH' and price.get('currency')=='INR' else float('inf')
                rows.sort(key=estimate)
            state.facilities=rows[:20];state.recommended_facility=None;state.status='AWAITING_SELECTION'
            names=[str(f.get('name') or f['parking_id']) for f in rows[:3]]
            answer=(f"I found {len(rows)} matching facilities. The first options are "+", ".join(names)+
                    ". Which would you like to check?" if rows else
                    "I couldn’t find a matching facility for that interval. Would you like to try another time or location?")
            if 'PMS_VERIFICATION_INCOMPLETE' in actions[0]['result'].get('warnings',[]):
                answer=('Some facilities could not be checked. '+answer if rows else
                        'I couldn’t verify the requested availability with the parking facilities. Please retry.')
            if actions[0].get('distributed_root'):
                if services.MODE=='deterministic_test':
                    answer='Independent workers completed the discovery in deterministic test mode. '+answer
                else:
                    pass  # The customer-facing answer already describes the verified results.
            record(dbconn,result['run_id'],'conversation','FACILITIES_PRESENTED',{'count':len(rows)})
            cards=_card_facilities(rows)
        elif result.get('plan',{}).get('status')=='BLOCKED_UNSUPPORTED_CONSTRAINTS':
            state.status='COLLECTING_INFORMATION'
            answer='One of your required constraints cannot be guaranteed by the current Parking Network/PMS filters. Please change that requirement or use supported filters (covered, accessible, EV charging).';cards=[]
        elif actions and actions[-1].get('status')=='AWAITING_CONFIRMATION':
            state.status='AWAITING_CONFIRMATION';state.pending_action=actions[-1].get('tool')
            from .main import digest
            state.pending_receipt_hash=digest(actions[-1]['receipt'])
            answer='Please review the actual booking terms and explicitly confirm before I make changes.'
            cards=[]
        elif actions and actions[-1].get('status')=='EXECUTED':
            state.status='COMPLETED'
            answer='I retrieved the current '+actions[-1]['tool'].replace('_',' ')+' from ParkFlow.'
            cards=[]
        else:
            state.status='COLLECTING_INFORMATION'
            answer=missing_question(state)
            if not answer and state.intent == 'search_parking' and result.get('plan', {}).get('status') == 'NEEDS_CLARIFICATION':
                answer='I have your trip details, but couldn’t complete the parking search. Please try again.'
            answer=answer or (result.get('plan',{}).get('clarification_questions') or ['Could you clarify your request?'])[0]
            cards=[]
        if fallback_used:
            answer=('Initial interpretation used a validated read-only fallback. ' if actions and actions[0].get('distributed_root') else 'Gemma is unavailable; using the verified search workflow. ')+answer
            record(dbconn,result['run_id'],'conversation','DETERMINISTIC_READ_FALLBACK',{'scope':'discovery_only'})
        append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
        reply=view(state,answer,cards,mode=('LIVE_MULTI_AGENT' if actions and actions[0].get('distributed_root')
                    and services.MODE != 'deterministic_test' else 'deterministic_fallback' if fallback_used else None))
        if actions and actions[-1].get('status')=='AWAITING_CONFIRMATION':
            reply['confirmation']={k:actions[-1][k] for k in ('receipt','preview','tool')}
        if actions and actions[-1].get('status')=='EXECUTED' and actions[-1].get('tool') not in {'search_parking','search_parking_filtered'}:
            reply['verified_result']=actions[-1]['result']
        return reply


def process_select_vehicle_retry(dbconn,user,session_hash,state,prepare):
    if not state.selected_slot or not state.selected_facility:return view(state,'Vehicle selected.')
    payload={'parking_id':state.selected_facility,'slot_code':state.selected_slot,
             'start_time':state.slots.start_time,'end_time':state.slots.end_time,'vehicle_id':state.slots.vehicle_id}
    import os
    if os.getenv('PARKFLOW_ORCHESTRATOR') == 'adaptive':
        outcome=adaptive_hold_preview(dbconn,user,state,prepare)
    else:
        outcome=traced_prepare(dbconn,user,state,'create_hold',payload,prepare,
                               required_features=state.slots.required_features)
    state.status='AWAITING_CONFIRMATION';state.pending_action='create_hold'
    from .main import digest
    state.pending_receipt_hash=digest(outcome['receipt'])
    answer='Review this parking hold and explicitly confirm when you are ready.'
    append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
    return view(state,answer,confirmation={'receipt':outcome['receipt'],'preview':outcome['preview'],'tool':'create_hold'})


def after_confirmation(dbconn,user,session_hash,tool,result):
    with locked(session_hash):
        state=load(dbconn,session_hash,user['id'])
        if state.pending_action!=tool:raise HTTPException(409,'This conversation has no matching pending action')
        state.pending_action=None;state.pending_receipt_hash=None
        state.status='COMPLETED'
        if tool=='create_hold':
            state.booking_id=result['reservation_id'];state.slots.hold_id=result['reservation_id']
            answer='Your temporary hold is ready. Say “continue to payment” and I’ll prepare the payment review before the hold expires.'
        elif tool=='cancel_booking':
            refund_status = result.get('refund_status')
            if refund_status == 'PROVIDER_REFUND_PROCESSED':
                answer = 'Your booking is cancelled and the Razorpay refund has been processed.'
            elif refund_status == 'PROVIDER_REFUND_PENDING':
                answer = 'Your booking is cancelled, but the Razorpay refund is still pending provider confirmation. Its status is marked for support reconciliation; I will not claim the money has been returned yet.'
            elif refund_status == 'PROVIDER_REFUND_FAILED':
                answer = 'Your booking is cancelled, but the payment provider rejected the refund. Please contact support; the refund is not confirmed.'
            elif refund_status == 'SIMULATED_REFUND_RECORDED':
                answer = 'Your demo booking is cancelled. A simulated refund was recorded; no real money moved.'
            else:
                answer = 'PMS confirmed the booking cancellation.'
        elif tool=='confirm_booking':
            if result.get('payment_status') == 'SUCCEEDED':
                state.payment_completed=True;state.payment_checkout_url=None
                answer='PMS verified your payment. Your reservation is confirmed; your access credential is ready below.'
            elif result.get('payment_status') == 'PENDING' and result.get('checkout_url'):
                state.payment_completed=False;state.payment_checkout_url=result['checkout_url'];state.status='PAYMENT_PENDING'
                answer='Your secure payment link is ready. Complete payment in the provider checkout, then return to My Bookings and verify the payment status.'
            else:
                state.payment_completed=False
                answer='The payment is not yet confirmed. Check My Bookings for the latest provider status before retrying.'
        else:answer='The confirmed action completed successfully.'
        append(state,'assistant',answer);save(dbconn,session_hash,user['id'],state)
        return view(state,answer)
