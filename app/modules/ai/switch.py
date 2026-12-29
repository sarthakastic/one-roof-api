"""Turns a prepared chore, favor or event into one of the others, keeping what was filled in.

The same rules as src/lib/switch-kind.ts in the client.
"""

import datetime as dt
import re
import uuid

from app.modules.ai.quick_add import ONE_PERSON_CHORE, ONE_PERSON_FAVOR
from app.modules.ai.schemas import Draft, DraftKind, DraftProposal
from app.modules.chores.models import Repeat

KINDS = (DraftKind.chore, DraftKind.favor, DraftKind.event)

# Chores have no time of their own, so theirs is at the end of the notes: "Bring a ladder · At 4:00 pm".
_NOTED_TIME = re.compile(r"(?:^|\s*·\s*)At (\d{1,2})(?::(\d{2}))?\s?(am|pm)$", re.IGNORECASE)


def can_switch(draft: Draft) -> bool:
    return draft.kind in KINDS


def switch(proposal: DraftProposal, to: DraftKind, me: uuid.UUID, today: dt.date) -> DraftProposal:
    # Always from what was first prepared, so going back and forth loses nothing.
    first = proposal.original or proposal
    if first.draft.kind is to:
        return first
    draft = switch_draft(first.draft, to, me, today)
    people = [p for p in first.people if p.user_id in draft.people]
    return DraftProposal(draft=draft, people=people, original=first)


def switch_draft(old: Draft, to: DraftKind, me: uuid.UUID, today: dt.date) -> Draft:
    notes, time = old.notes, old.time
    if old.kind is DraftKind.chore:
        notes, time = _take_time(notes)
    elif to is DraftKind.chore and time:
        notes, time = _note_time(notes, time), None

    day = old.date
    if to is DraftKind.event or time or old.repeat is Repeat.weekly:
        day = _first_day(old, today)
    others = [p for p in old.people if p != me]
    people = {
        DraftKind.chore: old.people,
        DraftKind.favor: others if len(others) == 1 else [],
        DraftKind.event: [],
    }[to]
    return Draft(
        kind=to,
        title=old.title,
        notes=notes,
        date=day,
        time=time,
        people=people,
        warnings=_warnings(old.warnings, to),
    )


def _first_day(draft: Draft, today: dt.date) -> dt.date:
    day = draft.date or today
    if draft.repeat is Repeat.weekly and draft.weekdays:
        while day.weekday() not in draft.weekdays:
            day += dt.timedelta(days=1)
    return day


def _note_time(notes: str | None, time: dt.time) -> str:
    said = f"At {time.hour % 12 or 12}:{time:%M} {'am' if time.hour < 12 else 'pm'}"
    return f"{notes[: 497 - len(said)]} · {said}" if notes else said


def _take_time(notes: str | None) -> tuple[str | None, dt.time | None]:
    found = _NOTED_TIME.search(notes or "")
    if not found:
        return notes, None
    hour, minute = int(found[1]), int(found[2] or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return notes, None
    time = dt.time(hour % 12 + (12 if found[3].lower() == "pm" else 0), minute)
    return notes[: found.start()] or None, time


def _warnings(warnings: list[str], to: DraftKind) -> list[str]:
    """Both kinds take one person, in their own words. Events take nobody."""
    about_people = {ONE_PERSON_CHORE, ONE_PERSON_FAVOR}
    instead = {DraftKind.chore: ONE_PERSON_CHORE, DraftKind.favor: ONE_PERSON_FAVOR}.get(to)
    swapped = [instead if w in about_people else w for w in warnings]
    return [w for w in swapped if w]
