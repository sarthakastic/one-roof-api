"""Finds cover for people who are away. The rotation itself never changes: only who does a
turn does. Callers hold the workspace lock and commit."""

import uuid
from collections import Counter
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name
from app.modules.availability.periods import away_between
from app.modules.chores.models import (
    OPEN_STATUSES,
    Chore,
    ChoreRotation,
    ChoreTurn,
    TurnStatus,
)
from app.modules.notifications.service import notify
from app.modules.users.models import User
from app.modules.workspaces.models import MemberRole, Workspace, WorkspaceMember


async def free_turns_while_away(
    db: AsyncSession, workspace: Workspace, turns: list[ChoreTurn], now: datetime
) -> None:
    """Of these turns, free the ones whose person is away that day, and ask someone to cover.

    Turns someone has already started stay with them.
    """
    turns = [t for t in turns if t.assignee_id and t.status is not TurnStatus.doing]
    if not turns:
        return
    first, last = min(t.due_date for t in turns), max(t.due_date for t in turns)
    periods = [p for p in await away_between(db, workspace.id, first, last) if p.cover_chores]
    freed = [
        t
        for t in turns
        if any(
            p.user_id == t.assignee_id and p.starts_on <= t.due_date <= p.ends_on for p in periods
        )
    ]
    for turn in freed:
        turn.covering_for_id, turn.assignee_id, turn.declined_by = turn.assignee_id, None, []
    await ask_for_cover(db, workspace, freed, now)


async def ask_for_cover(
    db: AsyncSession, workspace: Workspace, turns: list[ChoreTurn], now: datetime
) -> None:
    """Ask the least busy person who is home. People who share the chore are asked first."""
    if not turns:
        return
    for turn in turns:
        turn.suggested_id = None
    await db.flush()
    first, last = min(t.due_date for t in turns), max(t.due_date for t in turns)
    stays = list(
        await db.scalars(
            select(WorkspaceMember)
            .where(WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.left_at.is_(None))
            .order_by(WorkspaceMember.joined_at)
        )
    )
    periods = await away_between(db, workspace.id, first, last)
    chore_ids = {t.chore_id for t in turns}
    shared = await db.execute(
        select(ChoreRotation.chore_id, ChoreRotation.user_id).where(
            ChoreRotation.chore_id.in_(chore_ids)
        )
    )
    sharing = {(chore_id, user_id) for chore_id, user_id in shared}
    person = func.coalesce(ChoreTurn.assignee_id, ChoreTurn.suggested_id)
    counts = await db.execute(
        select(person, func.count())
        .join(Chore, Chore.id == ChoreTurn.chore_id)
        .where(
            Chore.archived_at.is_(None),
            ChoreTurn.workspace_id == workspace.id,
            ChoreTurn.status.in_(OPEN_STATUSES),
            ChoreTurn.due_date.between(first, last),
            person.is_not(None),
        )
        .group_by(person)
    )
    busy = Counter({user_id: count for user_id, count in counts})

    asked: dict[tuple[uuid.UUID | None, uuid.UUID | None], list[ChoreTurn]] = {}
    for turn in sorted(turns, key=lambda t: t.due_date):
        options = [
            s.user_id
            for s in stays
            if s.user_id != turn.covering_for_id
            and s.user_id not in turn.declined_by
            and not any(
                p.user_id == s.user_id and p.starts_on <= turn.due_date <= p.ends_on
                for p in periods
            )
        ]
        turn.suggested_id = min(
            options, key=lambda u: ((turn.chore_id, u) not in sharing, busy[u]), default=None
        )
        if turn.suggested_id:
            busy[turn.suggested_id] += 1
        asked.setdefault((turn.covering_for_id, turn.suggested_id), []).append(turn)

    rows = await db.execute(select(Chore.id, Chore.title).where(Chore.id.in_(chore_ids)))
    titles = {chore_id: title for chore_id, title in rows}
    admins = [s.user_id for s in stays if s.role is MemberRole.admin]
    for (away_id, suggested_id), group in asked.items():
        if away_id is None:
            continue
        notify(
            db,
            workspace=workspace,
            to=[suggested_id] if suggested_id else admins,
            actor=await db.get_one(User, away_id),
            action="chore.cover_asked" if suggested_id else "chore.nobody_to_cover",
            at=now,
            titles=list(dict.fromkeys(titles[t.chore_id] for t in group)),
            count=len(group),
            # Enough to find these turns again from a button in Telegram.
            away_id=str(away_id),
            chore_ids=sorted({str(t.chore_id) for t in group}),
            first=group[0].due_date.isoformat(),
            last=group[-1].due_date.isoformat(),
        )


async def give_back_turns(
    db: AsyncSession, workspace_id: uuid.UUID, user_id: uuid.UUID, first: date, last: date
) -> None:
    """Someone is home after all. Turns nobody has taken are theirs again."""
    for turn in await db.scalars(
        select(ChoreTurn)
        .where(
            ChoreTurn.workspace_id == workspace_id,
            ChoreTurn.covering_for_id == user_id,
            ChoreTurn.assignee_id.is_(None),
            ChoreTurn.status.in_(OPEN_STATUSES),
            ChoreTurn.due_date.between(first, last),
        )
        .execution_options(populate_existing=True)
    ):
        turn.assignee_id = user_id
        settle_cover(turn)


def settle_cover(turn: ChoreTurn) -> None:
    """Call after a turn gets a person: nobody needs to be asked any more."""
    if turn.assignee_id is None:
        return
    turn.suggested_id, turn.declined_by = None, []
    if turn.assignee_id == turn.covering_for_id:
        turn.covering_for_id = None


async def tell_away_person(
    db: AsyncSession,
    workspace: Workspace,
    turns: list[ChoreTurn],
    title: str,
    actor: User,
    now: datetime,
) -> None:
    """Let them know who is covering."""
    away_ids = {t.covering_for_id for t in turns if t.covering_for_id}
    helper_ids = {t.assignee_id for t in turns if t.assignee_id} - away_ids
    for helper_id in helper_ids:
        helper = await db.get_one(User, helper_id)
        notify(
            db,
            workspace=workspace,
            to=away_ids,
            actor=actor,
            action="chore.covered",
            at=now,
            title=title,
            count=len(turns),
            member_name=display_name(helper),
        )
