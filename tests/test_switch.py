import datetime as dt
import uuid

import pytest

from app.modules.ai.quick_add import ONE_PERSON_CHORE, ONE_PERSON_FAVOR
from app.modules.ai.schemas import Draft, DraftKind, DraftProposal
from app.modules.ai.switch import switch, switch_draft
from app.modules.chores.models import Repeat
from app.modules.chores.schemas import PersonRef

TODAY = dt.date(2026, 12, 29)  # a Tuesday
ME, RAHUL, PRIYA = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
chore, favor, event = DraftKind.chore, DraftKind.favor, DraftKind.event


def turned(to, **draft):
    return switch_draft(Draft(title="Tap", **draft), to, ME, TODAY)


@pytest.mark.parametrize(
    ("people", "asked"), [([RAHUL], [RAHUL]), ([ME], []), ([], []), ([ME, RAHUL], [RAHUL]), ([RAHUL, PRIYA], [])]
)
def test_a_favor_asks_one_person_or_everyone(people, asked):
    assert turned(favor, kind=chore, repeat="daily", people=people).people == asked


def test_a_chore_keeps_the_time_in_its_notes():
    made = turned(chore, kind=event, date=TODAY, time=dt.time(0, 5), notes="Bring a ladder")
    assert (made.notes, made.time, made.repeat) == ("Bring a ladder · At 12:05 am", None, Repeat.once)
    back = switch_draft(made, event, ME, TODAY)
    assert (back.notes, back.time) == ("Bring a ladder", dt.time(0, 5))


@pytest.mark.parametrize(
    ("notes", "left", "time"),
    [("At 9 pm", None, dt.time(21)), ("Meet at 9 pm", "Meet at 9 pm", None), ("At 99 pm", "At 99 pm", None), (None, None, None)],
)
def test_reading_the_time_back(notes, left, time):
    made = turned(event, kind=chore, notes=notes)
    assert (made.notes, made.time) == (left, time)


def test_long_notes_still_fit():
    assert len(turned(chore, kind=event, date=TODAY, time=dt.time(16), notes="x" * 500).notes) <= 500


def test_days():
    # Events need one. A weekly chore gives its first.
    assert turned(event, kind=favor).date == TODAY
    assert turned(event, kind=chore, repeat="weekly", weekdays=[4]).date == dt.date(2027, 1, 1)
    assert turned(favor, kind=chore).date is None
    # A favor with a time needs a day as well.
    assert turned(favor, kind=chore, notes="At 9 pm").date == TODAY


def test_warnings_fit_the_new_kind():
    other = "Is Rahool the same person as Rahul?"
    assert turned(favor, kind=chore, warnings=[ONE_PERSON_CHORE, other]).warnings == [ONE_PERSON_FAVOR, other]
    assert turned(event, kind=favor, warnings=[ONE_PERSON_FAVOR]).warnings == []


def test_going_back_restores_everything():
    draft = Draft(kind=chore, title="Mop", repeat="weekly", weekdays=[6], interval=2, people=[RAHUL, ME])
    first = DraftProposal(draft=draft, people=[PersonRef(user_id=RAHUL, name="Rahul"), PersonRef(user_id=ME, name="Asha")])
    as_favor = switch(first, favor, ME, TODAY)
    assert [p.name for p in as_favor.people] == ["Rahul"]
    as_event = switch(as_favor, event, ME, TODAY)
    assert as_event.people == [] and as_event.original == first
    assert switch(as_event, chore, ME, TODAY) == first
