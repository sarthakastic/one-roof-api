"""Creates turns and hands them round. Shared with the workspaces module, so it must not
import its service. Callers hold the workspace lock and commit."""

import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.chores.cover import ask_for_cover, free_turns_while_away
from app.modules.chores.models import (
    OPEN_STATUSES,
    Chore,
    ChoreRotation,
    ChoreTurn,
    Repeat,
    TurnStatus,
)
from app.modules.chores.recurrence import due_dates
from app.modules.workspaces.models import Workspace

DAYS_AHEAD = 30


def local_date(workspace: Workspace, at: datetime) -> date:
    return at.astimezone(ZoneInfo(workspace.timezone)).date()


async def get_rotation(db: AsyncSession, chore_id: uuid.UUID) -> list[uuid.UUID]:
    return list(
        await db.scalars(
            select(ChoreRotation.user_id)
            .where(ChoreRotation.chore_id == chore_id)
            .order_by(ChoreRotation.position)
        )
    )


def person_after(rotation: list[uuid.UUID], user_id: uuid.UUID | None) -> uuid.UUID | None:
    if user_id is None:
        return None
    return rotation[(rotation.index(user_id) + 1) % len(rotation)]


async def create_turns(db: AsyncSession, chore: Chore, today: date) -> None:
    """Create turns for the next 30 days, and always at least one upcoming turn.

    Dates that passed while nobody opened the flat are left out: a pile of old misses
    helps no one, and the rotation shouldn't move on for turns nobody saw.
    """
    horizon = today + timedelta(days=DAYS_AHEAD)
    since = chore.start_date if chore.repeat is Repeat.once else today
    if chore.generated_through is not None:
        since = max(since, chore.generated_through + timedelta(days=1))

    has_upcoming = await db.scalar(
        select(
            exists().where(
                ChoreTurn.chore_id == chore.id,
                ChoreTurn.status.in_(OPEN_STATUSES),
                ChoreTurn.due_date >= today,
            )
        )
    )
    # Turns finished early survive a schedule change, and may fall on a new due date.
    taken = set(
        await db.scalars(
            select(ChoreTurn.due_date).where(
                ChoreTurn.chore_id == chore.id, ChoreTurn.due_date >= since
            )
        )
    )
    rotation = await get_rotation(db, chore.id)
    through = horizon
    created = []
    for due in due_dates(chore.repeat, chore.interval, chore.weekdays, chore.start_date, since):
        if due > horizon and has_upcoming:
            break
        through = max(through, due)
        if due in taken:
            continue
        turn = ChoreTurn(
            chore_id=chore.id,
            workspace_id=chore.workspace_id,
            due_date=due,
            rotation_user_id=chore.next_user_id,
            assignee_id=chore.next_user_id,
            status=TurnStatus.pending,
        )
        db.add(turn)
        created.append(turn)
        chore.next_user_id = person_after(rotation, chore.next_user_id)
        has_upcoming = True
    if chore.generated_through is None or through > chore.generated_through:
        chore.generated_through = through
    await db.flush()
    workspace = await db.get_one(Workspace, chore.workspace_id)
    await free_turns_while_away(db, workspace, created, datetime.now(timezone.utc))


async def replan(
    db: AsyncSession, chore: Chore, rotation: list[uuid.UUID], today: date, *, was_once: bool
) -> None:
    """Rebuild the turns still to come after the schedule or people change.

    Finished, skipped and overdue turns stay, and so do ones people have pulled forward or
    started. A one-off chore only has one turn, so that always moves.
    """
    pending = select(ChoreTurn).where(ChoreTurn.chore_id == chore.id)
    if was_once:
        pending = pending.where(ChoreTurn.status.in_(OPEN_STATUSES))
    else:
        pending = pending.where(
            ChoreTurn.status == TurnStatus.pending, ChoreTurn.due_date >= today
        )
    replaced = list(await db.scalars(pending.order_by(ChoreTurn.due_date)))

    up_next = replaced[0].rotation_user_id if replaced else chore.next_user_id
    if up_next not in rotation:
        up_next = rotation[0] if rotation else None

    await db.execute(delete(ChoreRotation).where(ChoreRotation.chore_id == chore.id))
    db.add_all(
        ChoreRotation(chore_id=chore.id, user_id=user_id, position=i)
        for i, user_id in enumerate(rotation)
    )
    for turn in replaced:
        await db.delete(turn)
    chore.next_user_id = up_next
    chore.generated_through = None
    await db.flush()
    await create_turns(db, chore, today)


async def hand_over_chores(
    db: AsyncSession, workspace: Workspace, user_id: uuid.UUID, now: datetime
) -> list[str]:
    """Take someone who is leaving out of every chore. Returns the titles that were affected.

    Their upcoming turns go to the next person in the rotation. Overdue ones, and chores that
    were only theirs, are left for anyone.
    """
    today = local_date(workspace, now)
    chores = {
        c.id: c
        for c in await db.scalars(
            select(Chore)
            .where(Chore.workspace_id == workspace.id, Chore.archived_at.is_(None))
            .order_by(Chore.created_at)
        )
    }
    affected: set[uuid.UUID] = set()

    # They no longer count as away, so turns waiting for cover are handed over like the rest.
    asked = []
    for turn in await db.scalars(
        select(ChoreTurn).where(
            ChoreTurn.workspace_id == workspace.id,
            ChoreTurn.status.in_(OPEN_STATUSES),
            or_(ChoreTurn.covering_for_id == user_id, ChoreTurn.suggested_id == user_id),
        )
    ):
        if turn.covering_for_id == user_id:
            turn.assignee_id = turn.assignee_id or user_id
            turn.covering_for_id = turn.suggested_id = None
        elif turn.chore_id in chores:
            asked.append(turn)
    moved = []

    for chore in chores.values():
        old = await get_rotation(db, chore.id)
        if user_id not in old:
            continue
        affected.add(chore.id)
        successor = person_after(old, user_id) if len(old) > 1 else None
        rotation = [p for p in old if p != user_id]
        await db.execute(
            delete(ChoreRotation).where(
                ChoreRotation.chore_id == chore.id, ChoreRotation.user_id == user_id
            )
        )

        upcoming = list(
            await db.scalars(
                select(ChoreTurn)
                .where(
                    ChoreTurn.chore_id == chore.id,
                    ChoreTurn.status.in_(OPEN_STATUSES),
                    ChoreTurn.due_date >= today,
                )
                .order_by(ChoreTurn.due_date)
            )
        )
        up_next = upcoming[0].rotation_user_id if upcoming else chore.next_user_id
        if up_next == user_id:
            up_next = successor
        for turn in upcoming:
            # Someone else is covering it, or has already started.
            covered = turn.assignee_id != user_id and (
                turn.assignee_id != turn.rotation_user_id or turn.status is TurnStatus.doing
            )
            if not covered and turn.status is TurnStatus.doing:
                turn.status = TurnStatus.pending
            turn.rotation_user_id = up_next
            if not covered:
                turn.assignee_id = up_next
                moved.append(turn)
            up_next = person_after(rotation, up_next)
        chore.next_user_id = up_next

    # What's left: overdue turns, and turns they had agreed to cover for someone.
    leftovers = await db.scalars(
        select(ChoreTurn).where(
            ChoreTurn.workspace_id == workspace.id,
            ChoreTurn.status.in_(OPEN_STATUSES),
            ChoreTurn.assignee_id == user_id,
        )
    )
    for turn in leftovers:
        gives_back = turn.due_date >= today and turn.rotation_user_id != user_id
        turn.assignee_id = turn.rotation_user_id if gives_back else None
        if turn.status is TurnStatus.doing:
            turn.status = TurnStatus.pending
        if turn.chore_id in chores:
            affected.add(turn.chore_id)
    await db.flush()
    await free_turns_while_away(db, workspace, moved, now)
    await ask_for_cover(db, workspace, asked, now)
    return [c.title for c in chores.values() if c.id in affected]
