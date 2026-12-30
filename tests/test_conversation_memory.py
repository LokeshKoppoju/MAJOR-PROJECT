"""Bounded, typed conversation memory and relative-time correction regression tests."""
import datetime as dt
import sqlite3
import uuid
import pytest
from application.conversation_manager import (
    ChatState, new_state, append, explicit_updates, missing_question, save, load,
    view, EXPIRES, MAX_TURNS)

class Conn:
    def __init__(self, db): self.db=db
    def __call__(self): return self.db

@pytest.fixture
def memory_db():
    db=sqlite3.connect(':memory:');db.row_factory=sqlite3.Row
    db.executescript('CREATE TABLE conversation_state(session_hash TEXT PRIMARY KEY,user_id TEXT NOT NULL,slots_json TEXT NOT NULL,updated_at INTEGER NOT NULL,state_json TEXT)')
    return Conn(db),db

NOW=dt.datetime(2026,10,31,15,0,tzinfo=dt.timezone(dt.timedelta(hours=5,minutes=30)))

def test_conversation_followups_duration_and_correction():
    s=new_state()
    explicit_updates('Find parking in Hyderabad tomorrow evening',s,NOW)
    assert s.slots.origin=='Hyderabad' and 'time' in missing_question(s)
    explicit_updates('Around 6 PM',s,NOW)
    assert s.slots.start_time.startswith('2026-11-01T18:00:00')
    explicit_updates('Two hours',s,NOW)
    assert s.slots.duration_minutes==120 and s.slots.end_time.startswith('2026-11-01T20:00:00')
    explicit_updates('Car',s,NOW)
    assert missing_question(s) is None
    explicit_updates('Actually three hours',s,NOW)
    assert s.slots.duration_minutes==180 and s.slots.end_time.startswith('2026-11-01T21:00:00')
    explicit_updates('Tomorrow around 7 PM',s,NOW)
    assert s.slots.end_time.startswith('2026-11-01T22:00:00')

def test_no_invented_location_or_vehicle():
    s=new_state();explicit_updates('Find me parking near my office tomorrow evening',s,NOW)
    assert s.slots.origin is None and s.slots.vehicle_type is None
    assert s.pending_question is None
    explicit_updates('Use my current location',s,NOW)
    assert s.slots.origin is None and s.pending_question=='LOCATION_PERMISSION'

@pytest.mark.parametrize('text', ['Around 6 PM', 'around five for a couple hours', 'in two hours',
                                  'in the evening', 'near my office'])
def test_time_phrases_and_private_places_are_not_locations(text):
    s=new_state();explicit_updates(text,s,NOW)
    assert s.slots.origin is None

@pytest.mark.parametrize('text,place', [('Find parking near Five Lamps', 'Five Lamps'),
                                        ('Find parking near Road No 12', 'Road No 12'),
                                        ('Find parking in Hyderabad', 'Hyderabad')])
def test_real_places_are_still_recognised(text, place):
    s=new_state();explicit_updates(text,s,NOW)
    assert s.slots.origin==place

def test_session_scoping_expiry_and_reset(memory_db):
    make, db=memory_db
    s=new_state();s.slots.origin='Hyderabad';append(s,'user','hello')
    save(make,'session1','alice',s)
    assert load(make,'session1','alice').conversation_id==s.conversation_id
    assert load(make,'session1','bob').conversation_id!=s.conversation_id
    assert load(make,'session2','alice').conversation_id!=s.conversation_id
    db.execute('UPDATE conversation_state SET updated_at=0 WHERE session_hash=?',('session1',))
    assert load(make,'session1','alice').conversation_id!=s.conversation_id
    newer=new_state();save(make,'session1','alice',newer)
    assert load(make,'session1','alice').conversation_id==newer.conversation_id

def test_bounded_history_validation_and_presentation(memory_db):
    make,db=memory_db;s=new_state()
    for i in range(50):append(s,'user','message '+str(i))
    assert len(s.messages)==MAX_TURNS
    save(make,'session','alice',s)
    assert len(load(make,'session','alice').messages)==MAX_TURNS
    db.execute('UPDATE conversation_state SET state_json=? WHERE session_hash=?', ('{"invalid":true}','session'))
    assert load(make,'session','alice').conversation_id!=s.conversation_id
    assert 'proposed_tool_calls' not in view(s)

def test_date_without_time_never_invents_six_pm():
    s=new_state();explicit_updates('Find parking in Hyderabad tomorrow evening for two hours',s,NOW)
    assert s.slots.start_time is None
    assert s.slots.duration_minutes==120
    assert 'time' in missing_question(s)

def test_reject_past_time_and_reset_options_after_correction():
    s=new_state();explicit_updates('Find parking in Hyderabad today at 6 PM for two hours for a car',s,NOW)
    s.facilities=[{'parking_id':'PARK-001','name':'demo'}]
    s.selected_facility='PARK-001'
    explicit_updates('Actually three hours',s,NOW)
    assert s.facilities==[] and s.selected_facility is None
    late=dt.datetime(2026,10,31,21,0,tzinfo=NOW.tzinfo)
    t=new_state();explicit_updates('Today at 6 PM',t,late)
    assert t.slots.start_time is None and 'passed' in missing_question(t)


def test_dst_ambiguity_and_nonexistent_local_wall_time_are_not_guessed():
    from zoneinfo import ZoneInfo
    zone=ZoneInfo('America/New_York')
    s=new_state();s.facility_timezone='America/New_York'
    now=dt.datetime(2026,10,31,12,0,tzinfo=zone)
    explicit_updates('Tomorrow at 1:30 AM',s,now)
    assert s.slots.start_time is None and s.pending_question=='AMBIGUOUS_LOCAL_TIME'
    t=new_state();t.facility_timezone='America/New_York'
    before_spring=dt.datetime(2027,3,13,12,0,tzinfo=zone)
    explicit_updates('Tomorrow at 2:30 AM',t,before_spring)
    assert t.slots.start_time is None and t.pending_question=='AMBIGUOUS_LOCAL_TIME'


def test_unsupported_mandatory_features_are_retained_for_refusal():
    s=new_state()
    explicit_updates('Find secure guarded parking with car wash in Hyderabad tomorrow at 6 PM for two hours for a car',s,NOW)
    assert set(s.slots.required_features)=={'SECURITY','CAR_WASH'}
    assert missing_question(s) is None
    explicit_updates('Actually I need fast charging',s,NOW)
    assert 'FAST_CHARGING' in s.slots.required_features


def test_social_turns_are_non_mutating_and_mixed_requests_are_not_greetings(monkeypatch):
    import application.conversation_manager as cm
    from unittest.mock import Mock
    state=cm.new_state()
    state.intent='search_parking'
    state.slots.origin='Hyderabad'
    class DB:
        def __call__(self):return self
        def __enter__(self):return self
        def __exit__(self,*exc):return False
        def execute(self,*args):return Mock(fetchone=lambda:None)
    monkeypatch.setattr(cm,'load',lambda *args:state)
    monkeypatch.setattr(cm,'save',lambda *args:None)
    forbidden=Mock(side_effect=AssertionError('Gemma/planner should not be called for social-only turn'))
    monkeypatch.setattr(cm.services,'plan',forbidden)
    before=state.slots.model_dump()
    for text in ('Hi','Hello!','Good morning','Thanks','okay','cool'):
        reply=cm.process(DB,{'id':'alice'},'session',text,'message',None,forbidden,forbidden)
        assert reply['message'] and reply['conversation_id']==state.conversation_id
        assert state.slots.model_dump()==before
    forbidden.assert_not_called()
    assert not __import__('re').fullmatch(r'\\s*(hi|hello|hey)[!.,? ]*','Hi, find parking in Hyderabad',flags=__import__('re').I)


def test_time_first_then_date_and_vehicle_correction():
    s=new_state();explicit_updates('At 6 PM',s,NOW)
    assert s.pending_wall_time and s.slots.start_time is None
    explicit_updates('Tomorrow',s,NOW)
    assert s.slots.start_time.startswith('2026-11-01T18:00:00')
    explicit_updates('Car',s,NOW);s.slots.vehicle_id='old-vehicle'
    explicit_updates('SUV',s,NOW)
    assert s.slots.vehicle_id is None and s.slots.vehicle_type=='SUV'


def test_date_change_preserves_clock_and_resolves_conflicts():
    s=new_state()
    explicit_updates('Today at 6 pm in Hyderabad for two hours',s,NOW)
    explicit_updates('Actually tomorrow',s,NOW)
    assert s.slots.start_time.startswith('2026-11-01T18:00:00')
    assert s.slots.end_time.startswith('2026-11-01T20:00:00')
    explicit_updates('from 6 pm to 8 pm for three hours',s,NOW)
    assert not s.slots.end_time and 'disagree' in missing_question(s)
    explicit_updates('Three hours',s,NOW)
    assert s.slots.end_time.startswith('2026-11-01T21:00:00')
    explicit_updates('Today or tomorrow',s,NOW)
    assert s.slots.start_time is None and s.pending_question=='DATE_REQUIRED'


def test_duration_uses_elapsed_time_across_dst():
    s=new_state()
    s.facility_timezone='America/New_York'
    explicit_updates('Tomorrow from 12:30 am to 2:30 am',s,dt.datetime.fromisoformat('2026-10-31T10:00:00-04:00'))
    assert s.slots.duration_minutes==180
    assert s.slots.end_time=='2026-11-01T02:30:00-05:00'


def test_lara_budget_and_soft_preferences_reach_typed_context_and_can_be_corrected():
    s = new_state()
    explicit_updates(
        'Find parking near Gachibowli tomorrow at 6 PM for three hours under ₹100, preferably covered',
        s, NOW,
    )
    assert s.slots.origin == 'Gachibowli'
    assert s.slots.duration_minutes == 180
    assert s.slots.max_budget_minor == 10000
    assert 'COVERED' in s.slots.preferred_features
    assert not s.slots.required_features

    explicit_updates('Increase my budget to ₹150 and make it two hours', s, NOW)
    assert s.slots.max_budget_minor == 15000
    assert s.slots.duration_minutes == 120
    assert s.slots.end_time.startswith('2026-11-01T20:00:00')


def test_lara_required_features_price_range_distance_and_sort_preference():
    s = new_state()
    explicit_updates('Find parking in Hyderabad with EV charging within 2 km between ₹50 and ₹120, cheapest first', s, NOW)
    assert 'EV_CHARGING' in s.slots.required_features
    assert s.slots.max_distance_meters == 2000
    assert s.slots.preferred_price_min_minor == 5000
    assert s.slots.preferred_price_max_minor == 12000
    assert s.slots.max_budget_minor is None
    assert s.slots.price_preference == 'cheapest'
