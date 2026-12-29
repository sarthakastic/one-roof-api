"""Changes the assistant prepared: what they say, and saving them once they're approved."""

import datetime as dt
import uuid

from fastapi import HTTPException, status
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.schemas import DraftKind, DraftProposal, FavorProposal, Proposal, Stage, TurnProposal
from app.modules.ai.switch import KINDS, can_switch
from app.modules.calendar.schemas import EventInput
from app.modules.calendar.service import create_event
from app.modules.chores.models import Repeat
from app.modules.chores.schemas import ChoreInput, TurnResponse, TurnUpdate
from app.modules.chores.service import create_chore, get_board, update_turn
from app.modules.requests.schemas import RequestAction, RequestChange, RequestInput
from app.modules.requests.service import change_request, create_request
from app.modules.telegram.buttons import Row, button
from app.modules.telegram.wording import clock, day, join
from app.modules.users.models import User

PROPOSALS = TypeAdapter(list[Proposal])

_MOVES = {
    Stage.upcoming: "move back to Upcoming",
    Stage.todo: "move to To do",
    Stage.doing: "you're starting it",
    Stage.done: "mark as done",
    Stage.skipped: "skip it",
}
_FAVORS = {
    RequestAction.accept: "you'll do it",
    RequestAction.decline: "say you can't",
    RequestAction.release: "you can't do it after all",
    RequestAction.done: "mark as done",
    RequestAction.cancel: "not needed any more",
}
_WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _near(date: dt.date, today: dt.date) -> str:
    names = {-1: "yesterday", 0: "today", 1: "tomorrow"}
    return names.get((date - today).days) or day(date)


def describe(proposal: Proposal, today: dt.date) -> str:
    if isinstance(proposal, FavorProposal):
        request = proposal.request
        return f"“{request.title}” (asked by {request.requester.name}): {_FAVORS[proposal.action]}"
    if isinstance(proposal, TurnProposal):
        if proposal.give:
            who = proposal.assignee
            what = f"give to {who.name}" if who else "leave for anyone to do"
        else:
            what = _MOVES[proposal.to]
        return f"{proposal.title} ({_near(proposal.turn.due_date, today)}): {what}"

    draft, people = proposal.draft, [p.name for p in proposal.people]
    title = f"“{draft.title or 'Untitled'}”"
    when = [_near(draft.date, today)] if draft.date else []
    if draft.time:
        when.append(clock(draft.time))
    if draft.kind is DraftKind.chore:
        parts = ["New chore", title, f"for {join(people) or 'anyone'}"]
        if draft.repeat is Repeat.once:
            parts += when or ["today"]
        else:
            unit = {Repeat.daily: "day", Repeat.weekly: "week", Repeat.monthly: "month"}[draft.repeat]
            every = f"every {unit}" if draft.interval == 1 else f"every {draft.interval} {unit}s"
            parts.append(every + (f" on {join([_WEEKDAYS[d] for d in draft.weekdays])}" if draft.weekdays else ""))
            parts += [f"from {w}" for w in when[:1]]
        return ", ".join(parts)
    if draft.kind is DraftKind.favor:
        return ", ".join(["New favor", title, f"asking {join(people) or 'everyone'}", *when])
    if draft.kind is DraftKind.event:
        return ", ".join(["New event", title, *when])
    until = [f"to {_near(draft.end_date, today)}"] if draft.end_date else []
    return " ".join(["Days away:", *when[:1], *until])


def missing(proposal: Proposal) -> str | None:
    """Why it has to be finished in the app. The same rules as canSaveDraft in the client."""
    if not isinstance(proposal, DraftProposal):
        return None
    draft = proposal.draft
    if draft.kind is DraftKind.away:
        return "Add days away in One Roof, so you can choose whether to ask for cover."
    if draft.warnings:
        return " ".join(draft.warnings)
    if not draft.title:
        return "It needs a title."
    if draft.kind is DraftKind.event and not draft.date:
        return "It needs a date."
    return None


WAITING = "not approved yet"
_MAKE_IT = {
    DraftKind.chore: "Make it a chore",
    DraftKind.favor: "Make it a favor",
    DraftKind.event: "Make it an event",
}


def ready(proposals: list[Proposal]) -> list[Proposal]:
    return [p for p in proposals if not missing(p)]


def to_text(proposals: list[Proposal], today: dt.date) -> str:
    parts = ["\n".join(f"• {describe(p, today)}" for p in ready(proposals))]
    parts += [
        f"I can't add this from here yet:\n• {describe(p, today)}\n{missing(p)}"
        for p in proposals
        if missing(p)
    ]
    return "\n\n".join(filter(None, parts))


def to_note(proposal: Proposal, today: dt.date) -> str:
    """For the assistant, which knows this way of writing cards from the app's own chat."""
    if why := missing(proposal):
        return f"[Not a card, so it can't be approved here: {describe(proposal, today)}. {why}]"
    return f"[Card: {describe(proposal, today)}. {WAITING}]"


def to_rows(proposals: list[Proposal], id_: uuid.UUID) -> list[Row]:
    rows = []
    if count := len(ready(proposals)):
        label = "Approve" if count == 1 else "Approve all"
        rows.append([button(label, "p", "yes", id_), button("No", "p", "no", id_)])
    drafts = [
        (i, p.draft)
        for i, p in enumerate(proposals)
        if isinstance(p, DraftProposal) and can_switch(p.draft)
    ]
    for i, draft in drafts:
        title = draft.title if len(draft.title) <= 16 else f"{draft.title[:15].rstrip()}…"
        rows.append(
            [
                # With several, the button has to say which one it's about.
                button(_MAKE_IT[k] if len(drafts) == 1 else f"{title} → {k.value}", "p", k.value, id_, i)
                for k in KINDS
                if k is not draft.kind
            ]
        )
    return rows


def _same(a: TurnResponse, b: TurnResponse) -> bool:
    people = [(t.assignee and t.assignee.user_id, t.closed_by and t.closed_by.user_id) for t in (a, b)]
    return a.status is b.status and people[0] == people[1]


async def save(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, proposal: Proposal, today: dt.date
) -> str | None:
    """Through the same services as the app, which check everything again. Returns any news."""
    if isinstance(proposal, FavorProposal):
        change = RequestChange(action=proposal.action)
        await change_request(db, workspace_id, user, proposal.request.id, change)
    elif isinstance(proposal, TurnProposal):
        board = await get_board(db, workspace_id, user)
        now = next((t for t in board.turns if t.id == proposal.turn.id), None)
        if now is None or not _same(now, proposal.turn):
            raise HTTPException(status.HTTP_409_CONFLICT, "This has changed since. Please ask again.")
        if proposal.give:
            update = TurnUpdate(assignee_id=proposal.assignee and proposal.assignee.user_id)
        else:
            update = TurnUpdate(status=proposal.status)
        saved = await update_turn(db, workspace_id, user, proposal.turn.id, update)
        if saved.closed_by and saved.closed_by.user_id != user.id:
            return f"{saved.closed_by.name} got there first"
    else:
        await _add(db, workspace_id, user, proposal, today)
    return None


async def _add(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, proposal: DraftProposal, today: dt.date
) -> None:
    draft = proposal.draft
    about = {"title": draft.title, "notes": draft.notes}
    try:
        if draft.kind is DraftKind.chore:
            chore = ChoreInput(
                **about,
                repeat=draft.repeat,
                interval=draft.interval,
                weekdays=draft.weekdays,
                start_date=draft.date or today,
                people=draft.people,
            )
            await create_chore(db, workspace_id, user, chore)
        elif draft.kind is DraftKind.favor:
            asked = draft.people[0] if draft.people else None
            favor = RequestInput(**about, needed_by=draft.date, needed_time=draft.time, asked_id=asked)
            await create_request(db, workspace_id, user, favor)
        elif draft.kind is DraftKind.event:
            event = EventInput(**about, date=draft.date, time=draft.time)
            await create_event(db, workspace_id, user, event)
    except ValidationError:
        raise HTTPException(status.HTTP_409_CONFLICT, "Some details aren't right. Add it in One Roof.")
