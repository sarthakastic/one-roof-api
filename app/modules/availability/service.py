import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name, log_activity
from app.modules.availability.models import AwayPeriod, Presence
from app.modules.availability.periods import away_between
from app.modules.availability.schemas import (
    Availability,
    AwayInput,
    AwayResponse,
    PersonAvailability,
    PresenceInput,
)
from app.modules.chores.cover import free_turns_while_away, give_back_turns
from app.modules.chores.models import OPEN_STATUSES, Chore, ChoreTurn
from app.modules.chores.turns import local_date
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.modules.workspaces.service import lock_workspace, require_member


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def get_availability(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> Availability:
    await require_member(db, workspace_id, user)
    workspace = await db.get_one(Workspace, workspace_id)
    now = _now()
    today = local_date(workspace, now)

    away: dict[uuid.UUID, list[AwayResponse]] = {}
    for period in await away_between(db, workspace_id, today):
        away.setdefault(period.user_id, []).append(AwayResponse.model_validate(period))
    said = {
        p.user_id: p
        for p in await db.scalars(
            select(Presence)
            .where(Presence.workspace_id == workspace_id)
            .execution_options(populate_existing=True)
        )
        if p.until is None or p.until > now
    }
    residents = await db.scalars(
        select(User)
        .join(WorkspaceMember, WorkspaceMember.user_id == User.id)
        .where(WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.left_at.is_(None))
        .order_by(WorkspaceMember.joined_at)
    )
    people = []
    for person in residents:
        presence = said.get(person.id)
        people.append(
            PersonAvailability(
                user_id=person.id,
                name=display_name(person),
                status=presence and presence.status,
                message=presence and presence.message,
                until=presence and presence.until,
                away=away.get(person.id, []),
            )
        )
    return Availability(today=today, people=people)


async def set_presence(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: PresenceInput
) -> Availability:
    """Not logged: statuses are personal and change often, and the history is permanent."""
    await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    now = _now()
    if data.until is not None and not now < data.until <= now + timedelta(days=31):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick an end time in the next month"
        )
    presence = await db.get(Presence, (workspace_id, user.id))
    if presence is None:
        presence = Presence(workspace_id=workspace_id, user_id=user.id)
        db.add(presence)
    presence.status = data.status
    presence.message = data.message if data.status else None
    presence.until = data.until if data.status else None
    await db.commit()
    return await get_availability(db, workspace_id, user)


async def add_away(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: AwayInput
) -> Availability:
    workspace = await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    now = _now()
    today = local_date(workspace, now)
    if data.starts_on < today:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick today or a later date")
    if data.ends_on > today + timedelta(days=366):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick dates within a year")
    overlapping = await away_between(db, workspace_id, data.starts_on, data.ends_on)
    if any(p.user_id == user.id for p in overlapping):
        raise HTTPException(status.HTTP_409_CONFLICT, "You're already away on some of those days")

    db.add(AwayPeriod(workspace_id=workspace_id, user_id=user.id, **data.model_dump()))
    log_activity(
        db,
        workspace_id=workspace_id,
        actor=user,
        action="away.added",
        at=now,
        starts_on=data.starts_on.isoformat(),
        ends_on=data.ends_on.isoformat(),
    )
    if data.cover_chores:
        turns = await db.scalars(
            select(ChoreTurn)
            .join(Chore, Chore.id == ChoreTurn.chore_id)
            .where(
                Chore.archived_at.is_(None),
                ChoreTurn.workspace_id == workspace_id,
                ChoreTurn.assignee_id == user.id,
                ChoreTurn.status.in_(OPEN_STATUSES),
                ChoreTurn.due_date.between(data.starts_on, data.ends_on),
            )
            .execution_options(populate_existing=True)
        )
        await free_turns_while_away(db, workspace, list(turns), now)
    await db.commit()
    return await get_availability(db, workspace_id, user)


async def end_away(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, away_id: uuid.UUID
) -> Availability:
    """Cancel a trip, or come back early from one that has started."""
    workspace = await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    now = _now()
    today = local_date(workspace, now)
    period = await db.scalar(
        select(AwayPeriod)
        .where(
            AwayPeriod.id == away_id,
            AwayPeriod.workspace_id == workspace_id,
            AwayPeriod.user_id == user.id,
        )
        .execution_options(populate_existing=True)
    )
    if period is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Away dates not found")
    if period.cancelled_at is None and period.ends_on >= today:
        since, until = max(period.starts_on, today), period.ends_on
        started = period.starts_on < today
        if started:
            period.ends_on = today - timedelta(days=1)
        else:
            period.cancelled_at = now
        log_activity(
            db,
            workspace_id=workspace_id,
            actor=user,
            action="away.ended_early" if started else "away.cancelled",
            at=now,
            starts_on=period.starts_on.isoformat(),
            ends_on=until.isoformat(),
        )
        await give_back_turns(db, workspace_id, user.id, since, until)
    await db.commit()
    return await get_availability(db, workspace_id, user)
