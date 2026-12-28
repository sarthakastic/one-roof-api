import uuid
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name, log_activity
from app.modules.availability.periods import away_between
from app.modules.calendar.models import FlatEvent
from app.modules.calendar.schemas import (
    Calendar,
    CalendarFavor,
    CalendarTrip,
    CalendarTurn,
    EventInput,
    EventResponse,
)
from app.modules.chores.models import OPEN_STATUSES, Chore, ChoreTurn, TurnStatus
from app.modules.chores.schemas import PersonRef
from app.modules.chores.service import top_up
from app.modules.chores.turns import local_date
from app.modules.notifications.service import notify
from app.modules.requests.models import FavorRequest, RequestStatus
from app.modules.users.models import User
from app.modules.workspaces.models import MemberRole, Workspace, WorkspaceMember
from app.modules.workspaces.service import lock_workspace, require_member

# A month with the days around it fits easily.
MAX_DAYS = 62


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def get_calendar(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, start: date, end: date
) -> Calendar:
    stay = await require_member(db, workspace_id, user)
    if not timedelta(0) <= end - start <= timedelta(days=MAX_DAYS):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick up to two months")
    workspace = await db.get_one(Workspace, workspace_id)
    today = local_date(workspace, _now())
    await top_up(db, workspace_id, today)

    events = list(
        await db.scalars(
            select(FlatEvent)
            .where(
                FlatEvent.workspace_id == workspace_id,
                FlatEvent.cancelled_at.is_(None),
                FlatEvent.date.between(start, end),
            )
            .order_by(FlatEvent.date, FlatEvent.time.asc().nulls_first(), FlatEvent.created_at)
        )
    )
    turns = (
        await db.execute(
            select(ChoreTurn, Chore.title, Chore.archived_at)
            .join(Chore, Chore.id == ChoreTurn.chore_id)
            .where(
                ChoreTurn.workspace_id == workspace_id,
                ChoreTurn.due_date.between(start, end),
                # What was done stays, even after the chore is archived.
                or_(
                    ChoreTurn.status == TurnStatus.done,
                    and_(ChoreTurn.status.in_(OPEN_STATUSES), Chore.archived_at.is_(None)),
                ),
            )
            .order_by(ChoreTurn.due_date, Chore.created_at)
            .execution_options(populate_existing=True)
        )
    ).all()
    favors = list(
        await db.scalars(
            select(FavorRequest)
            .where(
                FavorRequest.workspace_id == workspace_id,
                FavorRequest.status != RequestStatus.cancelled,
                FavorRequest.needed_by.between(start, end),
            )
            .order_by(
                FavorRequest.needed_by,
                FavorRequest.needed_time.asc().nulls_last(),
                FavorRequest.created_at,
            )
        )
    )
    trips = await away_between(db, workspace_id, start, end)

    def person_of(turn: ChoreTurn) -> uuid.UUID | None:
        return turn.closed_by if turn.status is TurnStatus.done else turn.assignee_id

    people = await _people(
        db,
        [e.created_by for e in events]
        + [person_of(t) for t, _, _ in turns]
        + [i for f in favors for i in (f.created_by, f.helper_id)]
        + [p.user_id for p in trips],
    )
    return Calendar(
        today=today,
        events=[_to_event(e, people[e.created_by], stay) for e in events],
        turns=[
            CalendarTurn(
                id=t.id,
                chore_id=t.chore_id if archived_at is None else None,
                title=title,
                date=t.due_date,
                status=t.status,
                person=people.get(person_of(t)),
            )
            for t, title, archived_at in turns
        ],
        favors=[
            CalendarFavor(
                id=f.id,
                title=f.title,
                date=f.needed_by,
                time=f.needed_time,
                status=f.status,
                requester=people[f.created_by],
                helper=people.get(f.helper_id),
            )
            for f in favors
        ],
        trips=[
            CalendarTrip(
                id=p.id,
                person=people[p.user_id],
                starts_on=p.starts_on,
                ends_on=p.ends_on,
                note=p.note,
            )
            for p in trips
        ],
    )


# --- Events -----------------------------------------------------------------


async def get_event(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, event_id: uuid.UUID
) -> EventResponse:
    stay = await require_member(db, workspace_id, user)
    return await _respond(db, await _find(db, workspace_id, event_id), stay)


async def create_event(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: EventInput
) -> EventResponse:
    workspace = await lock_workspace(db, workspace_id)
    stay = await require_member(db, workspace_id, user)
    now = _now()
    _check_date(data.date, local_date(workspace, now))
    event = FlatEvent(
        id=uuid.uuid4(), workspace_id=workspace_id, created_by=user.id, **data.model_dump()
    )
    db.add(event)
    await _tell(db, workspace, event, user, "event.added", now)
    await db.commit()
    return await _respond(db, event, stay)


async def update_event(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, event_id: uuid.UUID, data: EventInput
) -> EventResponse:
    workspace, stay, event = await _open_for_change(db, workspace_id, user, event_id)
    now = _now()
    if data.date != event.date:
        _check_date(data.date, local_date(workspace, now))
    old_title = event.title
    values = data.model_dump()
    changes = [field for field, value in values.items() if getattr(event, field) != value]
    for field in changes:
        setattr(event, field, values[field])
    if changes:
        extra = {"old_title": old_title} if "title" in changes else {}
        await _tell(db, workspace, event, user, "event.updated", now, changes=changes, **extra)
    await db.commit()
    return await _respond(db, event, stay)


async def cancel_event(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, event_id: uuid.UUID
) -> None:
    workspace, _, event = await _open_for_change(db, workspace_id, user, event_id)
    now = _now()
    event.cancelled_at = now
    await _tell(db, workspace, event, user, "event.cancelled", now)
    await db.commit()


# --- Helpers ----------------------------------------------------------------


def _check_date(day: date, today: date) -> None:
    if not today <= day <= today + timedelta(days=366):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick a date from today to a year from now"
        )


async def _find(db: AsyncSession, workspace_id: uuid.UUID, event_id: uuid.UUID) -> FlatEvent:
    event = await db.scalar(
        select(FlatEvent)
        .where(FlatEvent.id == event_id, FlatEvent.workspace_id == workspace_id)
        .execution_options(populate_existing=True)
    )
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Event not found")
    return event


async def _open_for_change(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, event_id: uuid.UUID
) -> tuple[Workspace, WorkspaceMember, FlatEvent]:
    workspace = await lock_workspace(db, workspace_id)
    stay = await require_member(db, workspace_id, user)
    event = await _find(db, workspace_id, event_id)
    if not _can_edit(event, stay):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only an admin or the person who added it can do that"
        )
    if event.cancelled_at is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This event was cancelled")
    return workspace, stay, event


def _can_edit(event: FlatEvent, stay: WorkspaceMember) -> bool:
    return stay.role is MemberRole.admin or event.created_by == stay.user_id


async def _tell(
    db: AsyncSession,
    workspace: Workspace,
    event: FlatEvent,
    actor: User,
    action: str,
    at: datetime,
    **data: Any,
) -> None:
    """Add it to the history and tell everyone else who lives here."""
    data |= {
        "event_id": str(event.id),
        "title": event.title,
        "date": event.date.isoformat(),
        "time": event.time and event.time.isoformat("minutes"),
    }
    log_activity(db, workspace_id=workspace.id, actor=actor, action=action, at=at, **data)
    residents = await db.scalars(
        select(WorkspaceMember.user_id).where(
            WorkspaceMember.workspace_id == workspace.id, WorkspaceMember.left_at.is_(None)
        )
    )
    notify(db, workspace=workspace, to=residents, actor=actor, action=action, at=at, **data)


async def _people(
    db: AsyncSession, ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID | None, PersonRef]:
    users = await db.scalars(select(User).where(User.id.in_({i for i in ids if i})))
    return {u.id: PersonRef(user_id=u.id, name=display_name(u)) for u in users}


async def _respond(db: AsyncSession, event: FlatEvent, stay: WorkspaceMember) -> EventResponse:
    people = await _people(db, [event.created_by])
    return _to_event(event, people[event.created_by], stay)


def _to_event(event: FlatEvent, creator: PersonRef, stay: WorkspaceMember) -> EventResponse:
    return EventResponse(
        id=event.id,
        title=event.title,
        notes=event.notes,
        date=event.date,
        time=event.time,
        created_by=creator,
        cancelled=event.cancelled_at is not None,
        can_edit=_can_edit(event, stay) and event.cancelled_at is None,
    )
