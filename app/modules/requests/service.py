import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name, log_activity
from app.modules.availability.periods import away_on
from app.modules.chores.schemas import PersonRef
from app.modules.chores.turns import local_date
from app.modules.notifications.service import notify
from app.modules.requests.models import ACTIVE_STATUSES, FavorRequest, RequestStatus
from app.modules.requests.schemas import (
    RequestAction,
    RequestChange,
    RequestInput,
    RequestList,
    RequestResponse,
)
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.modules.workspaces.service import lock_workspace, require_member

# Closed requests stay in the list this long. The history keeps them for good.
DAYS_SHOWN = 14


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def list_requests(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> RequestList:
    await require_member(db, workspace_id, user)
    workspace = await db.get_one(Workspace, workspace_id)
    now = _now()
    requests = list(
        await db.scalars(
            select(FavorRequest)
            .where(
                FavorRequest.workspace_id == workspace_id,
                or_(
                    FavorRequest.status.in_(ACTIVE_STATUSES),
                    FavorRequest.closed_at >= now - timedelta(days=DAYS_SHOWN),
                ),
            )
            .order_by(
                FavorRequest.needed_by.asc().nulls_last(),
                FavorRequest.needed_time.asc().nulls_last(),
                FavorRequest.created_at,
            )
        )
    )
    return RequestList(
        today=local_date(workspace, now), requests=await _to_responses(db, requests)
    )


async def create_request(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, data: RequestInput
) -> RequestResponse:
    workspace = await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    now = _now()
    today = local_date(workspace, now)
    if data.needed_by and not today <= data.needed_by <= today + timedelta(days=366):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick a date from today to a year from now"
        )
    if data.needed_time and not data.needed_by:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Pick a date for that time")
    if data.asked_id == user.id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "You can't ask yourself")
    residents = await _residents(db, workspace_id)
    if data.asked_id and data.asked_id not in residents:
        raise HTTPException(status.HTTP_409_CONFLICT, "The person you asked no longer lives here")

    request = FavorRequest(
        id=uuid.uuid4(), workspace_id=workspace_id, created_by=user.id, **data.model_dump()
    )
    db.add(request)
    extra = await _person_data(db, data.asked_id)
    _log(db, request, user, "request.created", now, **extra)
    _notify(
        db,
        workspace,
        request,
        [data.asked_id] if data.asked_id else residents - await away_on(db, workspace_id, today),
        user,
        "request.asked_you" if data.asked_id else "request.created",
        now,
    )
    await db.commit()
    return (await _to_responses(db, [request]))[0]


async def change_request(
    db: AsyncSession, workspace_id: uuid.UUID, user: User, request_id: uuid.UUID, data: RequestChange
) -> RequestResponse:
    workspace = await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user)
    request = await db.scalar(
        select(FavorRequest)
        .where(FavorRequest.id == request_id, FavorRequest.workspace_id == workspace_id)
        .execution_options(populate_existing=True)
    )
    if request is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Request not found")

    change = {
        RequestAction.accept: _accept,
        RequestAction.decline: _decline,
        RequestAction.release: _release,
        RequestAction.done: _finish,
        RequestAction.cancel: _cancel,
        RequestAction.reopen: _reopen,
    }[data.action]
    await change(db, workspace, request, user, _now())
    await db.commit()
    return (await _to_responses(db, [request]))[0]


# --- Changes ----------------------------------------------------------------
# Repeating a change that already happened does nothing, so a double tap is harmless.


async def _accept(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    if request.created_by == user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "You asked for this one")
    if request.status is RequestStatus.accepted and request.helper_id == user.id:
        return
    if request.status is RequestStatus.accepted:
        helper = await db.get_one(User, request.helper_id)
        raise HTTPException(
            status.HTTP_409_CONFLICT, f"{display_name(helper)} is already helping with this"
        )
    _check_active(request)
    request.status, request.helper_id = RequestStatus.accepted, user.id
    _log(db, request, user, "request.accepted", now)
    _notify(db, workspace, request, [request.created_by], user, "request.accepted", now)


async def _decline(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    _check_active(request)
    if request.status is not RequestStatus.open or request.asked_id != user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "You're not being asked for this any more")
    request.asked_id = None
    _log(db, request, user, "request.declined", now)
    _notify(db, workspace, request, [request.created_by], user, "request.declined", now)
    await _tell_the_others(db, workspace, request, user, now)


async def _release(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    """The helper can't do it after all."""
    _check_active(request)
    if request.helper_id != user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "You're not helping with this")
    request.status = RequestStatus.open
    request.helper_id = request.asked_id = None
    _log(db, request, user, "request.released", now)
    _notify(db, workspace, request, [request.created_by], user, "request.released", now)
    await _tell_the_others(db, workspace, request, user, now)


async def _finish(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    _check_involved(request, user)
    if request.status is RequestStatus.done:
        return
    _check_active(request)
    if request.status is RequestStatus.open:
        raise HTTPException(status.HTTP_409_CONFLICT, "Nobody has taken this on yet")
    request.status, request.closed_at = RequestStatus.done, now
    extra = {} if user.id == request.helper_id else await _person_data(db, request.helper_id)
    _log(db, request, user, "request.done", now, **extra)
    _notify(
        db,
        workspace,
        request,
        [request.created_by, request.helper_id],
        user,
        "request.done" if user.id == request.helper_id else "request.confirmed",
        now,
    )


async def _cancel(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    if request.created_by != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the person who asked can do that")
    if request.status is RequestStatus.cancelled:
        return
    _check_active(request)
    request.status, request.closed_at = RequestStatus.cancelled, now
    _log(db, request, user, "request.cancelled", now)
    to = [request.helper_id or request.asked_id]
    _notify(db, workspace, request, to, user, "request.cancelled", now)


async def _reopen(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    """Undo done or cancelled."""
    _check_involved(request, user)
    if request.status in ACTIVE_STATUSES:
        return
    if request.status is RequestStatus.cancelled and request.created_by != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the person who asked can do that")
    residents = await _residents(db, workspace.id)
    if request.created_by not in residents:
        raise HTTPException(status.HTTP_409_CONFLICT, "The person who asked no longer lives here")
    was = request.status
    if request.helper_id not in residents:
        request.helper_id = None
    if request.asked_id not in residents:
        request.asked_id = None
    request.status = RequestStatus.accepted if request.helper_id else RequestStatus.open
    request.closed_at = None
    _log(db, request, user, "request.reopened", now, was=was.value)
    to = [request.created_by, request.helper_id or request.asked_id]
    _notify(db, workspace, request, to, user, "request.reopened", now)


# --- Helpers ----------------------------------------------------------------


def _check_active(request: FavorRequest) -> None:
    if request.status is RequestStatus.done:
        raise HTTPException(status.HTTP_409_CONFLICT, "This is already done")
    if request.status is RequestStatus.cancelled:
        raise HTTPException(status.HTTP_409_CONFLICT, "This is no longer needed")


def _check_involved(request: FavorRequest, user: User) -> None:
    if user.id not in (request.created_by, request.helper_id):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, "Only the person who asked or is helping can do that"
        )


async def _residents(db: AsyncSession, workspace_id: uuid.UUID) -> set[uuid.UUID]:
    return set(
        await db.scalars(
            select(WorkspaceMember.user_id).where(
                WorkspaceMember.workspace_id == workspace_id, WorkspaceMember.left_at.is_(None)
            )
        )
    )


async def _person_data(db: AsyncSession, user_id: uuid.UUID | None) -> dict[str, str]:
    if user_id is None:
        return {}
    person = await db.get_one(User, user_id)
    return {"member_id": str(user_id), "member_name": display_name(person)}


def _log(
    db: AsyncSession, request: FavorRequest, actor: User, action: str, at: datetime, **data: Any
) -> None:
    log_activity(
        db,
        workspace_id=request.workspace_id,
        actor=actor,
        action=action,
        at=at,
        request_id=str(request.id),
        title=request.title,
        **data,
    )


def _notify(
    db: AsyncSession,
    workspace: Workspace,
    request: FavorRequest,
    to: Any,
    actor: User,
    action: str,
    at: datetime,
    **data: Any,
) -> None:
    notify(
        db,
        workspace=workspace,
        to=to,
        actor=actor,
        action=action,
        at=at,
        request_id=str(request.id),
        title=request.title,
        **data,
    )


async def _tell_the_others(
    db: AsyncSession, workspace: Workspace, request: FavorRequest, user: User, now: datetime
) -> None:
    """It's open to everyone now, so tell the people who weren't asked before."""
    requester = await db.get_one(User, request.created_by)
    others = await _residents(db, workspace.id) - {request.created_by}
    others -= await away_on(db, workspace.id, local_date(workspace, now))
    _notify(
        db,
        workspace,
        request,
        others,
        user,
        "request.needs_someone",
        now,
        member_name=display_name(requester),
    )


async def _to_responses(db: AsyncSession, requests: list[FavorRequest]) -> list[RequestResponse]:
    ids = {i for r in requests for i in (r.created_by, r.asked_id, r.helper_id) if i}
    people = {
        u.id: PersonRef(user_id=u.id, name=display_name(u))
        for u in await db.scalars(select(User).where(User.id.in_(ids)))
    }
    return [
        RequestResponse(
            id=r.id,
            title=r.title,
            notes=r.notes,
            needed_by=r.needed_by,
            needed_time=r.needed_time,
            status=r.status,
            requester=people[r.created_by],
            asked=people.get(r.asked_id),
            helper=people.get(r.helper_id),
            created_at=r.created_at,
            closed_at=r.closed_at,
        )
        for r in requests
    ]
