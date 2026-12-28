"""Changes the assistant can prepare. Nothing here saves anything.

The model names a card in words. We find the real one, check the change makes sense, and hand it
to the browser as a proposal. Approving it calls the same endpoint as doing it by hand, which
checks everything again.
"""

import datetime as dt
import uuid
from difflib import SequenceMatcher
from typing import Any

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.quick_add import FIELDS, Extraction, Flatmate, match_person, to_draft
from app.modules.ai.schemas import DraftProposal, FavorProposal, Proposal, Stage, TurnProposal
from app.modules.availability.service import get_availability
from app.modules.chores.models import OPEN_STATUSES, TurnStatus
from app.modules.chores.schemas import ChoreBoard, PersonRef, TurnResponse
from app.modules.chores.service import get_board
from app.modules.requests.models import RequestStatus
from app.modules.requests.schemas import RequestAction, RequestResponse
from app.modules.requests.service import list_requests
from app.modules.users.models import User


class CantPrepare(Exception):
    """Why a change can't be prepared, written for the model to act on or pass on."""


_CHORE = {"type": "string", "description": "The chore's title, or the closest words for it"}
_DATE = {
    "type": "string",
    "description": "Which day's turn, YYYY-MM-DD. Leave out unless a day was said.",
}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "move_chore",
        "description": "Prepare moving a chore card to another column: upcoming, todo, doing, done "
        "or skipped. Use done when the person says they finished it ('bartan ho gaye', 'maine "
        "kachra nikal diya'), doing when they are starting it, todo to put it back.",
        "parameters": {
            "type": "object",
            "properties": {
                "chore": _CHORE,
                "to": {"type": "string", "enum": [s.value for s in Stage]},
                "date": _DATE,
            },
            "required": ["chore", "to"],
        },
    },
    {
        "name": "give_chore",
        "description": "Prepare giving one turn of a chore to someone else, taking it, or leaving "
        "it for anyone.",
        "parameters": {
            "type": "object",
            "properties": {
                "chore": _CHORE,
                "person": {"type": "string", "description": 'A name, "me", or "anyone"'},
                "date": _DATE,
            },
            "required": ["chore", "person"],
        },
    },
    {
        "name": "change_favor",
        "description": "Prepare a change to a favor that was already asked for: accept (the person "
        "will do it), decline, release (they can't do it after all), done, or cancel (they don't "
        "need it any more).",
        "parameters": {
            "type": "object",
            "properties": {
                "favor": {"type": "string", "description": "The favor's title, or the closest words"},
                "action": {
                    "type": "string",
                    "enum": [a.value for a in RequestAction if a is not RequestAction.reopen],
                },
            },
            "required": ["favor", "action"],
        },
    },
    {
        "name": "add_item",
        "description": "Prepare something new: a chore (housework, repeating or given to someone), "
        "a favor (asking for help or to get something, once), an event (something happening at the "
        "flat), or days the person will be away. Titles are short, in their own words, without "
        "names, dates or times. repeat, interval and weekdays are only for chores: every 3 days is "
        "daily with interval 3.",
        "parameters": {
            "type": "object",
            "properties": {
                **FIELDS,
                "kind": {"type": "string", "enum": ["chore", "favor", "event", "away"]},
                "people": {
                    **FIELDS["people"],
                    "description": 'Who does or is asked. "me" for the person, "everyone" for all.',
                },
                "notes": {"type": "string"},
                "date": {"type": "string", "description": "YYYY-MM-DD. For away, the first day."},
                "end_date": {"type": "string", "description": "YYYY-MM-DD, the last day away"},
                "time": {"type": "string", "description": "HH:MM, only if an hour was said"},
            },
            "required": ["kind", "title"],
        },
    },
]
NAMES = {tool["name"] for tool in TOOLS}


async def prepare(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    user: User,
    name: str,
    args: dict[str, Any],
    said: str,
    now: dt.datetime,
) -> Proposal:
    """`said` is what the person typed, and `now` is on the flat's clock."""
    if name == "move_chore":
        return _move(await get_board(db, workspace_id, user), user.id, args)
    if name == "change_favor":
        requests = (await list_requests(db, workspace_id, user)).requests
        return _change_favor(requests, user.id, args)

    people = (await get_availability(db, workspace_id, user)).people
    flatmates = [Flatmate(user_id=p.user_id, name=p.name) for p in people]
    if name == "give_chore":
        return _give(await get_board(db, workspace_id, user), flatmates, user.id, args)
    return _add(flatmates, user.id, args, said, now)


# --- Finding what was meant --------------------------------------------------


def _closest(words: object, titles: list[str]) -> list[str]:
    """The titles these words could mean: the same, then containing them, then spelled alike."""
    wanted = " ".join(str(words or "").casefold().split())
    if not wanted:
        return []
    names = {t: t.casefold() for t in titles}
    return (
        [t for t, n in names.items() if n == wanted]
        or [t for t, n in names.items() if wanted in n or n in wanted]
        or [t for t, n in names.items() if SequenceMatcher(None, n, wanted).ratio() >= 0.75]
    )


def _one_title(words: object, titles: list[str], what: str) -> str:
    unique = list(dict.fromkeys(titles))
    found = _closest(words, unique)
    if len(found) == 1:
        return found[0]
    if found:
        raise CantPrepare(f"Several {what} match: {'; '.join(found)}. Ask which one, unless it's clear.")
    if not unique:
        raise CantPrepare(f"There are no {what}.")
    raise CantPrepare(
        f"No {what} match. These exist: {'; '.join(unique[:40])}. If one of them is clearly what "
        "was meant, also in another language, try again with its exact title. Otherwise say so."
    )


def _find_turns(board: ChoreBoard, args: dict[str, Any]) -> tuple[str, list[TurnResponse]]:
    """The chore's title and its turns, the likeliest ones first."""
    title = _one_title(args.get("chore"), [c.title for c in board.chores], "chores")
    ids = {c.id for c in board.chores if c.title == title}
    turns = [t for t in board.turns if t.chore_id in ids]
    if args.get("date"):
        day = str(args["date"])
        on_day = [t for t in turns if t.due_date.isoformat() == day]
        if not on_day:
            days = ", ".join(sorted({t.due_date.isoformat() for t in turns})[:5]) or "none"
            raise CantPrepare(f"{title} has no turn on {day}. Its turns are on: {days}.")
        return title, on_day

    today = board.today
    is_open = [t for t in turns if t.status in OPEN_STATUSES]
    return title, [
        *[t for t in is_open if t.status is TurnStatus.doing],
        *[t for t in is_open if t.status is not TurnStatus.doing and t.due_date == today],
        *reversed([t for t in is_open if t.status is not TurnStatus.doing and t.due_date < today]),
        *[t for t in is_open if t.status is not TurnStatus.doing and t.due_date > today],
        *[t for t in turns if t.status not in OPEN_STATUSES],
    ]


# --- Chores ------------------------------------------------------------------


def stage_of(turn: TurnResponse, today: dt.date) -> Stage:
    """The column a card is in. The same rules as stageOf in the client."""
    if turn.status in (TurnStatus.done, TurnStatus.skipped, TurnStatus.doing):
        return Stage(turn.status.value)
    if turn.status is TurnStatus.pending and turn.due_date > today:
        return Stage.upcoming
    return Stage.todo


def _move(board: ChoreBoard, me: uuid.UUID, args: dict[str, Any]) -> TurnProposal:
    try:
        to = Stage(args.get("to"))
    except ValueError:
        raise CantPrepare("`to` has to be upcoming, todo, doing, done or skipped.")
    title, turns = _find_turns(board, args)
    closing = to in (Stage.done, Stage.skipped)
    closed_today = any(t.status not in OPEN_STATUSES for t in turns)

    def fits(turn: TurnResponse) -> bool:
        is_open, later = turn.status in OPEN_STATUSES, turn.due_date > board.today
        if stage_of(turn, board.today) is to:
            return False
        if closing:
            # "The dishes are done" said twice must not tick off tomorrow's as well.
            ahead = stage_of(turn, board.today) is Stage.upcoming
            return is_open and not (ahead and closed_today and not args.get("date"))
        if to is Stage.upcoming:
            return later
        return True

    if to is Stage.todo and not args.get("date"):
        # Putting something back means what was started or finished, before pulling one forward.
        order = {Stage.doing: 0, Stage.done: 1, Stage.skipped: 1}
        turns = sorted(turns, key=lambda t: order.get(stage_of(t, board.today), 2))
    turn = next((t for t in turns if fits(t)), None)
    if turn is None:
        if to is Stage.upcoming:
            raise CantPrepare(f"{title} is due today or late, so it can't go back to upcoming.")
        raise CantPrepare(f"{title} is already in {to.value}, or has no turn that can go there.")
    if to is Stage.doing and turn.status is TurnStatus.doing and turn.assignee:
        raise CantPrepare(f"{turn.assignee.name} is already doing {title}.")

    status = {
        Stage.upcoming: TurnStatus.pending,
        # A card due today or earlier is in "to do" by itself.
        Stage.todo: TurnStatus.todo if turn.due_date > board.today else TurnStatus.pending,
        Stage.doing: TurnStatus.doing,
        Stage.done: TurnStatus.done,
        Stage.skipped: TurnStatus.skipped,
    }[to]
    return TurnProposal(title=title, turn=turn, to=to, status=status)


def _give(
    board: ChoreBoard, flatmates: list[Flatmate], me: uuid.UUID, args: dict[str, Any]
) -> TurnProposal:
    title, turns = _find_turns(board, args)
    turn = next((t for t in turns if t.status in OPEN_STATUSES), None)
    if turn is None:
        raise CantPrepare(f"{title} has no turn left to give away.")

    name = str(args.get("person") or "").strip()
    person = None
    if name.casefold() not in ("anyone", "nobody", "everyone", ""):
        matches = match_person(name, flatmates, me)
        if len(matches) != 1:
            names = ", ".join(p.name for p in flatmates)
            raise CantPrepare(f"It isn't clear who {name[:50]} is. The people here are: {names}.")
        person = PersonRef(user_id=matches[0].user_id, name=matches[0].name)
    if (person and person.user_id) == (turn.assignee and turn.assignee.user_id):
        whose = f"already {person.name}'s" if person else "already open to anyone"
        raise CantPrepare(f"{title} on {turn.due_date} is {whose}.")
    return TurnProposal(title=title, turn=turn, give=True, assignee=person)


# --- Favors ------------------------------------------------------------------


def _allowed(request: RequestResponse, me: uuid.UUID) -> set[RequestAction]:
    """The same rules as actionsFor in the client."""
    mine = request.requester.user_id == me
    helping = request.helper is not None and request.helper.user_id == me
    if request.status is RequestStatus.open:
        if mine:
            return {RequestAction.cancel}
        asked = request.asked is not None and request.asked.user_id == me
        return {RequestAction.accept, RequestAction.decline} if asked else {RequestAction.accept}
    if request.status is RequestStatus.accepted:
        if mine:
            return {RequestAction.done, RequestAction.cancel}
        return {RequestAction.done, RequestAction.release} if helping else set()
    return set()


def _change_favor(
    requests: list[RequestResponse], me: uuid.UUID, args: dict[str, Any]
) -> FavorProposal:
    try:
        action = RequestAction(args.get("action"))
    except ValueError:
        raise CantPrepare("`action` has to be accept, decline, release, done or cancel.")
    active = [r for r in requests if r.status in (RequestStatus.open, RequestStatus.accepted)]
    title = _one_title(args.get("favor"), [r.title for r in active], "open favors")
    named = [r for r in active if r.title == title]
    request = next((r for r in named if action in _allowed(r, me)), None)
    if request is None:
        helper = named[0].helper
        raise CantPrepare(
            f"The person can't {action.value} “{title}”. It was asked by {named[0].requester.name}, "
            f"and {helper.name + ' is helping' if helper else 'nobody has taken it on yet'}."
        )
    return FavorProposal(request=request, action=action)


# --- New things --------------------------------------------------------------


def _add(
    flatmates: list[Flatmate], me: uuid.UUID, args: dict[str, Any], said: str, now: dt.datetime
) -> DraftProposal:
    blank = {"notes": None, "people": [], "date": None, "end_date": None, "time": None}
    chore_only = {"repeat": "once", "interval": 1, "weekdays": []}
    given = {k: v for k, v in args.items() if v is not None}
    try:
        extraction = Extraction.model_validate({**blank, **chore_only, **given})
    except ValidationError:
        raise CantPrepare("Some fields weren't valid. Check the kinds of values and try again.")
    if extraction.kind == "unclear":
        raise CantPrepare("`kind` has to be chore, favor, event or away.")
    draft = to_draft(said, extraction, flatmates, me, now)
    if draft.kind is None:
        raise CantPrepare(" ".join(draft.warnings) or "That can't be added.")
    names = {p.user_id: p.name for p in flatmates}
    return DraftProposal(draft=draft, people=[PersonRef(user_id=p, name=names[p]) for p in draft.people])
