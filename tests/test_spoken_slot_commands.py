import pytest
from application.spoken_selection import match_selection

SLOTS=[{'slot_code':'EV01'}]

@pytest.mark.parametrize('text',['EV','EV 1','E V zero one','eevee zero one','book the slot available'])
def test_single_slot_commands_prepare_only(text):
    assert match_selection(text,'SLOTS_AVAILABLE',[],SLOTS)==('select_slot','EV01')

def test_no_guess_on_wrong_or_ambiguous_code():
    assert match_selection('PV01','SLOTS_AVAILABLE',[],SLOTS) is None
    assert match_selection('EV','SLOTS_AVAILABLE',[],SLOTS+[{'slot_code':'EV02'}]) is None
    assert match_selection('book the slot available','SLOTS_AVAILABLE',[],SLOTS+[{'slot_code':'EV02'}]) is None
    assert match_selection('yes','SLOTS_AVAILABLE',[],SLOTS) is None
