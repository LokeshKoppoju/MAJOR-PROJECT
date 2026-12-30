import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from application.conversation_manager import new_state, explicit_updates, missing_question
from application.spoken_selection import match_selection
from application.conversation_language import phrase_question


@pytest.mark.parametrize("text", ["tomorrow at 4:00 p.m.", "tomorrow at 4 p m", "tomorrow at 4 PM"])
def test_dictated_time(text):
    s=new_state()
    now=dt.datetime(2026, 12, 19, 10, tzinfo=ZoneInfo("Asia/Kolkata"))
    explicit_updates(text,s,now)
    explicit_updates("two hours",s,now)
    assert s.slots.start_time.startswith("2026-12-20T16:00")
    assert s.slots.end_time.startswith("2026-12-20T18:00")


def test_date_question_asks_only_time():
    s=new_state()
    explicit_updates("tomorrow evening",s)
    s.slots.origin="Hyderabad"
    assert "What time" in missing_question(s)


def test_spoken_selection_is_bounded():
    slots=[{"slot_code":"A01"},{"slot_code":"A03"}]
    assert match_selection("Select A zero one","SLOTS_AVAILABLE",[],slots)==("select_slot","A01")
    assert match_selection("don't select A zero one","SLOTS_AVAILABLE",[],slots) is None
    assert match_selection("Select B zero one","SLOTS_AVAILABLE",[],slots) is None


def test_test_mode_does_not_call_model(monkeypatch):
    monkeypatch.setenv("GEMMA_MODE","deterministic_test")
    assert phrase_question("Where should I search?",[])=="Where should I search?"
