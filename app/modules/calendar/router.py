import uuid
from datetime import date

from fastapi import APIRouter, Depends, status

from app.core.deps import CurrentUser, DbSession
from app.modules.activity.limits import limit_changes
from app.modules.calendar import service
from app.modules.calendar.schemas import Calendar, EventInput, EventResponse

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["calendar"], dependencies=[Depends(limit_changes)])


@router.get("/calendar")
async def get_calendar(
    workspace_id: uuid.UUID, start: date, end: date, user: CurrentUser, db: DbSession
) -> Calendar:
    return await service.get_calendar(db, workspace_id, user, start, end)


@router.post("/events", status_code=status.HTTP_201_CREATED)
async def create_event(
    workspace_id: uuid.UUID, data: EventInput, user: CurrentUser, db: DbSession
) -> EventResponse:
    return await service.create_event(db, workspace_id, user, data)


@router.get("/events/{event_id}")
async def get_event(
    workspace_id: uuid.UUID, event_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> EventResponse:
    return await service.get_event(db, workspace_id, user, event_id)


@router.put("/events/{event_id}")
async def update_event(
    workspace_id: uuid.UUID,
    event_id: uuid.UUID,
    data: EventInput,
    user: CurrentUser,
    db: DbSession,
) -> EventResponse:
    return await service.update_event(db, workspace_id, user, event_id, data)


@router.delete("/events/{event_id}", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_event(
    workspace_id: uuid.UUID, event_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> None:
    await service.cancel_event(db, workspace_id, user, event_id)
