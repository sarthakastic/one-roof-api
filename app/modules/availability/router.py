import uuid

from fastapi import APIRouter, Depends, status

from app.core.deps import CurrentUser, DbSession
from app.modules.activity.limits import limit_changes
from app.modules.availability import service
from app.modules.availability.schemas import Availability, AwayInput, PresenceInput

router = APIRouter(prefix="/workspaces/{workspace_id}/availability", tags=["availability"], dependencies=[Depends(limit_changes)])


@router.get("")
async def get_availability(
    workspace_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> Availability:
    return await service.get_availability(db, workspace_id, user)


@router.put("/me")
async def set_presence(
    workspace_id: uuid.UUID, data: PresenceInput, user: CurrentUser, db: DbSession
) -> Availability:
    return await service.set_presence(db, workspace_id, user, data)


@router.post("/away", status_code=status.HTTP_201_CREATED)
async def add_away(
    workspace_id: uuid.UUID, data: AwayInput, user: CurrentUser, db: DbSession
) -> Availability:
    return await service.add_away(db, workspace_id, user, data)


@router.delete("/away/{away_id}")
async def end_away(
    workspace_id: uuid.UUID, away_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> Availability:
    return await service.end_away(db, workspace_id, user, away_id)
