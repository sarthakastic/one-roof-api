import uuid

from fastapi import APIRouter, Depends, status

from app.core.deps import CurrentUser, DbSession
from app.modules.activity.limits import limit_changes
from app.modules.requests import service
from app.modules.requests.schemas import RequestChange, RequestInput, RequestList, RequestResponse

router = APIRouter(prefix="/workspaces/{workspace_id}/requests", tags=["requests"], dependencies=[Depends(limit_changes)])


@router.get("")
async def list_requests(workspace_id: uuid.UUID, user: CurrentUser, db: DbSession) -> RequestList:
    return await service.list_requests(db, workspace_id, user)


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_request(
    workspace_id: uuid.UUID, data: RequestInput, user: CurrentUser, db: DbSession
) -> RequestResponse:
    return await service.create_request(db, workspace_id, user, data)


@router.patch("/{request_id}")
async def change_request(
    workspace_id: uuid.UUID,
    request_id: uuid.UUID,
    data: RequestChange,
    user: CurrentUser,
    db: DbSession,
) -> RequestResponse:
    return await service.change_request(db, workspace_id, user, request_id, data)
