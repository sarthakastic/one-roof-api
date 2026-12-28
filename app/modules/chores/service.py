import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name, log_activity
from app.modules.chores.cover import ask_for_cover, settle_cover, tell_away_person
from app.modules.chores.models import (
    OPEN_STATUSES,
    Chore,
    ChoreRotation,
    ChoreTurn,
    Repeat,
    TurnStatus,
)
from app.modules.chores.schemas import (
    ChoreBoard,
    ChoreInput,
    ChoreResponse,
    CoverAnswer,
    PersonRef,
    TurnResponse,
    TurnUpdate,
)
from app.modules.chores.turns import DAYS_AHEAD, create_turns, get_rotation, local_date, replan
from app.modules.notifications.service import notify
from app.modules.users.models import User
from app.modules.workspaces.models import MemberRole, Workspace, WorkspaceMember
from app.modules.workspaces.service import lock_workspace, require_member

# Each one creates its turns a month ahead. One-off chores don't count.
MAX_REPEATING = 100
SCHEDULE_FIELDS = ("repeat", "interval", "weekdays", "start_date")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --- Reading ----------------------------------------------------------------


async def get_board(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> ChoreBoard:
    stay = await require_member(db, workspace_id, user)
    workspace = await db.get_one(Workspace, workspace_id)
    now = _now()
    today = local_date(workspace, now)
    await top_up(db, workspace_id, today)

    chores = list(
        await db.scalars(
            select(Chore)
            .where(Chore.workspace_id == workspace_id, Chore.archived_at.is_(None))
            .order_by(Chore.created_at)
            .execution_options(populate_existing=True)
        )
    )
    day_start = datetime.combine(today, time.min, ZoneInfo(workspace.timezone))
    turns = list(
        await db.scalars(
            select(ChoreTurn)
            .join(Chore, Chore.id == ChoreTurn.chore_id)
            .where(
                ChoreTurn.workspace_id == workspace_id,
                Chore.archived_at.is_(None),
                or_(ChoreTurn.status.in_(OPEN_STATUSES), ChoreTurn.closed_at >= day_start),
            )
            .order_by(ChoreTurn.due_date, Chore.created_at)
            .execution_options(populate_existing=True)
        )
    )
    people: dict[uuid.UUID, list[PersonRef]] = {}
    for chore_id, person in await db.execute(
        select(ChoreRotation.chore_id, User)
        .join(User, User.id == ChoreRotation.user_id)
        .where(ChoreRotation.chore_id.in_([c.id for c in chores]))
        .order_by(ChoreRotation.position)
    ):
        people.setdefault(chore_id, []).append(_to_ref(person))

    names = await _names(db, turns)
    return ChoreBoard(
        today=today,
        chores=[_to_chore(c, people.get(c.id, []), stay) for c in chores],
        turns=[_to_turn(t, names) for t in turns],
    )


async def top_up(db: AsyncSession, workspace_id: uuid.UUID, today: date) -> None:
    """Turns are created when someone opens the flat, so no background job is needed."""
    stale = (
        select(Chore)
        .where(
            Chore.workspace_id == workspace_id,
            Chore.archived_at.is_(None),
            Chore.repeat != Repeat.once,
            Chore.generated_through < today + timedelta(days=DAYS_AHEAD),
        )
        .execution_options(populate_existing=True)
    )
    if (await db.scalars(stale.limit(1))).first() is None:
        return
    # Two people may open the flat together: look again once the other one is done.
    await lock_workspace(db, workspace_id)
    for chore in list(await db.scalars(stale)):
        await create_turns(db, chore, today)
    await db.commit()


# --- Chores -----------------------------------------------------------------


async def create_chore(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: ChoreInput
) -> ChoreResponse:
    workspace = await lock_workspace(db, workspace_id)
    stay = await require_member(db, workspace_id, user)
    now = _now()
    today = local_date(workspace, now)
    people = await _check_people(db, workspace_id, data.people)
    _check_start(data.start_date, today)
    if data.repeat is not Repeat.once:
        await _check_room(db, workspace_id)

    chore = Chore(
        workspace_id=workspace_id,
        created_by=user.id,
        **data.model_dump(exclude={"people"}),
    )
    db.add(chore)
    await db.flush()
    await replan(db, chore, data.people, today, was_once=False)
    _log(db, chore, user, "chore.created", now)
    if chore.repeat is Repeat.once:
        # Nobody if that person is away then. In that case someone has been asked to cover.
        given = await db.scalars(
            select(ChoreTurn.assignee_id).where(ChoreTurn.chore_id == chore.id)
        )
        _notify_given(db, workspace, chore, user, list(given), chore.start_date, now)
    await db.commit()
    return _to_chore(chore, people, stay)


async def update_chore(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, chore_id: uuid.UUID, data: ChoreInput
) -> ChoreResponse:
    workspace = await lock_workspace(db, workspace_id)
    stay = await require_member(db, workspace_id, user)
    chore = await _get_chore(db, workspace_id, chore_id)
    _check_can_edit(chore, stay)
    now = _now()
    today = local_date(workspace, now)
    people = await _check_people(db, workspace_id, data.people)
    if data.start_date != chore.start_date:
        _check_start(data.start_date, today)

    old_title, was_once = chore.title, chore.repeat is Repeat.once
    if was_once and data.repeat is not Repeat.once:
        await _check_room(db, workspace_id)
    changed = {f for f, v in data.model_dump(exclude={"people"}).items() if getattr(chore, f) != v}
    for field in changed:
        setattr(chore, field, getattr(data, field))
    people_changed = data.people != await get_rotation(db, chore.id)
    schedule_changed = bool(changed.intersection(SCHEDULE_FIELDS))
    if people_changed or schedule_changed:
        await replan(db, chore, data.people, today, was_once=was_once)

    changes = [
        name
        for name, happened in (
            ("title", "title" in changed),
            ("notes", "notes" in changed),
            ("schedule", schedule_changed),
            ("people", people_changed),
        )
        if happened
    ]
    if changes:
        extra = {"old_title": old_title} if "title" in changed else {}
        _log(db, chore, user, "chore.updated", now, changes=changes, **extra)
    await db.commit()
    return _to_chore(chore, people, stay)


async def archive_chore(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, chore_id: uuid.UUID
) -> None:
    await lock_workspace(db, workspace_id)
    stay = await require_member(db, workspace_id, user)
    chore = await _get_chore(db, workspace_id, chore_id)
    _check_can_edit(chore, stay)
    now = _now()
    chore.archived_at = now
    _log(db, chore, user, "chore.archived", now)
    await db.commit()


# --- Turns ------------------------------------------------------------------


async def update_turn(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, turn_id: uuid.UUID, data: TurnUpdate
) -> TurnResponse:
    workspace = await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    turn = await db.scalar(
        select(ChoreTurn).where(ChoreTurn.id == turn_id, ChoreTurn.workspace_id == workspace_id)
    )
    if turn is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This chore has changed. Please refresh.")
    chore = await _get_chore(db, workspace_id, turn.chore_id)
    now = _now()

    if data.status is None:
        await _reassign(db, workspace, chore, turn, user, data.assignee_id, now)
    elif data.status in OPEN_STATUSES:
        await _reopen_or_move(db, chore, turn, user, data, now)
    else:
        await _close(db, workspace, chore, turn, user, data.status, now)
    await db.commit()

    return _to_turn(turn, await _names(db, [turn]))


async def answer_cover(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: CoverAnswer
) -> None:
    """Take on, or say no to, turns of someone who is away."""
    workspace = await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    now = _now()
    waiting = select(ChoreTurn).where(
        ChoreTurn.workspace_id == workspace_id,
        ChoreTurn.id.in_(data.turn_ids),
        ChoreTurn.status.in_(OPEN_STATUSES),
        ChoreTurn.assignee_id.is_(None),
    )
    if not data.accept:
        waiting = waiting.where(ChoreTurn.suggested_id == user.id)
    turns = list(await db.scalars(waiting.execution_options(populate_existing=True)))
    if not turns:
        raise HTTPException(status.HTTP_409_CONFLICT, "This has already been sorted out")

    by_chore: dict[uuid.UUID, list[ChoreTurn]] = {}
    for turn in turns:
        by_chore.setdefault(turn.chore_id, []).append(turn)
        if data.accept:
            turn.assignee_id = user.id
            settle_cover(turn)
        else:
            turn.declined_by = [*turn.declined_by, user.id]
    for chore_id, group in by_chore.items():
        chore = await _get_chore(db, workspace_id, chore_id)
        away_id = group[0].covering_for_id
        extra = await _member_data(db, away_id) if away_id else {}
        action = "chore.covered" if data.accept else "chore.cover_declined"
        _log(db, chore, user, action, now, count=len(group), **extra)
        if data.accept:
            await tell_away_person(db, workspace, group, chore.title, user, now)
    if not data.accept:
        await ask_for_cover(db, workspace, turns, now)
    await db.commit()


async def _reopen_or_move(
    db: AsyncSession, chore: Chore, turn: ChoreTurn, user: User, data: TurnUpdate, now: datetime
) -> None:
    """Move an open turn between stages, or bring a finished one back."""
    old, new = turn.status, data.status
    assignee_id = turn.assignee_id
    if "assignee_id" in data.model_fields_set:
        assignee_id = data.assignee_id
        if assignee_id is not None:
            await _check_people(db, chore.workspace_id, [assignee_id])
    elif new is TurnStatus.doing:
        if old is TurnStatus.doing and assignee_id != user.id:
            name = (await _member_data(db, assignee_id))["member_name"]
            raise HTTPException(status.HTTP_409_CONFLICT, f"{name} is already on it")
        # Whoever starts it takes it on. The rotation order isn't affected.
        assignee_id = user.id
    elif assignee_id and not await _lives_here(db, chore.workspace_id, assignee_id):
        assignee_id = None

    if (old, turn.assignee_id) == (new, assignee_id):
        return
    turn.status, turn.assignee_id = new, assignee_id
    turn.closed_by = turn.closed_at = None
    settle_cover(turn)

    extra = {}
    if assignee_id and assignee_id != user.id:
        extra = await _member_data(db, assignee_id)
    if new is TurnStatus.doing:
        action = "chore.started"
    elif old in (TurnStatus.done, TurnStatus.skipped):
        action, extra = "chore.reopened", {"was": old.value}
    elif new is TurnStatus.todo and old is TurnStatus.pending:
        action = "chore.pulled_forward"
    else:
        action = "chore.put_back"
    _log_turn(db, chore, turn, user, action, now, **extra)


async def _close(
    db: AsyncSession,
    workspace: Workspace,
    chore: Chore,
    turn: ChoreTurn,
    user: User,
    new: TurnStatus,
    now: datetime,
) -> None:
    if turn.status is new:
        # Two people ticked it off at once. The first one keeps the credit.
        return
    _check_open(turn)
    turn.status, turn.closed_by, turn.closed_at = new, user.id, now
    action = "chore.done" if new is TurnStatus.done else "chore.skipped"
    extra = {}
    if turn.assignee_id and turn.assignee_id != user.id:
        extra = await _member_data(db, turn.assignee_id)
    _log_turn(db, chore, turn, user, action, now, **extra)
    await db.flush()
    if chore.repeat is not Repeat.once:
        await create_turns(db, chore, local_date(workspace, now))


async def _reassign(
    db: AsyncSession,
    workspace: Workspace,
    chore: Chore,
    turn: ChoreTurn,
    user: User,
    assignee_id: uuid.UUID | None,
    now: datetime,
) -> None:
    _check_open(turn)
    if assignee_id == turn.assignee_id:
        return
    extra: dict[str, Any] = {}
    if assignee_id is not None:
        await _check_people(db, chore.workspace_id, [assignee_id])
        extra = await _member_data(db, assignee_id)
    turn.assignee_id = assignee_id
    settle_cover(turn)
    if turn.status is TurnStatus.doing:
        # The new person hasn't started yet.
        turn.status = TurnStatus.pending
    _log_turn(db, chore, turn, user, "chore.reassigned", now, **extra)
    _notify_given(db, workspace, chore, user, [assignee_id], turn.due_date, now)
    await tell_away_person(db, workspace, [turn], chore.title, user, now)


# --- Helpers ----------------------------------------------------------------


async def _get_chore(db: AsyncSession, workspace_id: uuid.UUID, chore_id: uuid.UUID) -> Chore:
    chore = await db.scalar(
        select(Chore)
        .where(Chore.id == chore_id, Chore.workspace_id == workspace_id)
        .execution_options(populate_existing=True)
    )
    if chore is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Chore not found")
    if chore.archived_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This chore was archived")
    return chore


def _check_open(turn: ChoreTurn) -> None:
    if turn.status not in OPEN_STATUSES:
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"Someone already marked this as {turn.status.value}"
        )


def _can_edit(chore: Chore, stay: WorkspaceMember) -> bool:
    return stay.role is MemberRole.admin or chore.created_by == stay.user_id


def _check_can_edit(chore: Chore, stay: WorkspaceMember) -> None:
    if not _can_edit(chore, stay):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only an admin or the person who added it can do that"
        )


def _check_start(start: date, today: date) -> None:
    if start < today:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick today or a later date")
    if start > today + timedelta(days=366):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick a date within a year")


async def _check_room(db: AsyncSession, workspace_id: uuid.UUID) -> None:
    count = await db.scalar(
        select(func.count()).where(
            Chore.workspace_id == workspace_id,
            Chore.archived_at.is_(None),
            Chore.repeat != Repeat.once,
        )
    )
    if count >= MAX_REPEATING:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"A flat can have up to {MAX_REPEATING} repeating chores. Archive one first.",
        )


async def _check_people(
    db: AsyncSession, workspace_id: uuid.UUID, user_ids: list[uuid.UUID]
) -> list[PersonRef]:
    found = {
        u.id: _to_ref(u)
        for u in await db.scalars(
            select(User)
            .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
            .where(
                and_(
                    WorkspaceMember.workspace_id == workspace_id,
                    WorkspaceMember.left_at.is_(None),
                    User.id.in_(user_ids),
                )
            )
        )
    }
    if len(found) != len(user_ids):
        raise HTTPException(status.HTTP_409_CONFLICT, "Someone you picked no longer lives here")
    return [found[i] for i in user_ids]


async def _names(db: AsyncSession, turns: list[ChoreTurn]) -> dict[uuid.UUID, PersonRef]:
    ids = {
        i
        for t in turns
        for i in (t.assignee_id, t.closed_by, t.covering_for_id, t.suggested_id)
        if i
    }
    return {u.id: _to_ref(u) for u in await db.scalars(select(User).where(User.id.in_(ids)))}


async def _lives_here(db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID) -> bool:
    return (
        await db.scalar(
            select(WorkspaceMember.id).where(
                WorkspaceMember.workspace_id == workspace_id,
                WorkspaceMember.user_id == user_id,
                WorkspaceMember.left_at.is_(None),
            )
        )
        is not None
    )


async def _member_data(db: AsyncSession, user_id: uuid.UUID) -> dict[str, str]:
    member = await db.get_one(User, user_id)
    return {"member_id": str(user_id), "member_name": display_name(member)}


def _log(
    db: AsyncSession, chore: Chore, actor: User, action: str, at: datetime, **data: Any
) -> None:
    log_activity(
        db,
        workspace_id=chore.workspace_id,
        actor=actor,
        action=action,
        at=at,
        chore_id=str(chore.id),
        title=chore.title,
        **data,
    )


def _log_turn(
    db: AsyncSession,
    chore: Chore,
    turn: ChoreTurn,
    actor: User,
    action: str,
    at: datetime,
    **data: Any,
) -> None:
    _log(db, chore, actor, action, at, due_date=turn.due_date.isoformat(), **data)


def _notify_given(
    db: AsyncSession,
    workspace: Workspace,
    chore: Chore,
    actor: User,
    to: list[uuid.UUID | None],
    due_date: date,
    at: datetime,
) -> None:
    notify(
        db,
        workspace=workspace,
        to=to,
        actor=actor,
        action="chore.given",
        at=at,
        chore_id=str(chore.id),
        title=chore.title,
        due_date=due_date.isoformat(),
    )


def _to_ref(user: User) -> PersonRef:
    return PersonRef(user_id=user.id, name=display_name(user))


def _to_chore(chore: Chore, people: list[PersonRef], stay: WorkspaceMember) -> ChoreResponse:
    return ChoreResponse(
        id=chore.id,
        title=chore.title,
        notes=chore.notes,
        repeat=chore.repeat,
        interval=chore.interval,
        weekdays=chore.weekdays,
        start_date=chore.start_date,
        people=people,
        can_edit=_can_edit(chore, stay),
    )


def _to_turn(turn: ChoreTurn, names: dict[uuid.UUID, PersonRef]) -> TurnResponse:
    return TurnResponse(
        id=turn.id,
        chore_id=turn.chore_id,
        due_date=turn.due_date,
        status=turn.status,
        assignee=names.get(turn.assignee_id),
        covering_for=names.get(turn.covering_for_id),
        suggested=names.get(turn.suggested_id),
        closed_by=names.get(turn.closed_by),
        closed_at=turn.closed_at,
    )
