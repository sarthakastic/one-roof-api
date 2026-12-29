import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.core.deps import CurrentUser, DbSession, RealUser, get_real_user
from app.core.ids import RowId
from app.modules.activity.limits import limit_changes
from app.modules.workspaces import service
from app.modules.workspaces.schemas import (
    HistoryPage,
    MemberResponse,
    MembershipUpdate,
    RoleUpdate,
    WorkspaceCreate,
    WorkspaceDetail,
    WorkspaceList,
    WorkspaceUpdate,
)

router = APIRouter(prefix="/workspaces", tags=["workspaces"], dependencies=[Depends(limit_changes)])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_workspace(
    data: WorkspaceCreate, user: RealUser, db: DbSession
) -> WorkspaceDetail:
    return await service.create_workspace(db, user, data)


@router.get("")
async def list_workspaces(user: CurrentUser, db: DbSession) -> WorkspaceList:
    return await service.list_workspaces(db, user)


@router.get("/{workspace_id}")
async def get_workspace(workspace_id: uuid.UUID, user: CurrentUser, db: DbSession) -> WorkspaceDetail:
    return await service.get_workspace(db, workspace_id, user)


@router.patch("/{workspace_id}")
async def update_workspace(
    workspace_id: uuid.UUID, data: WorkspaceUpdate, user: CurrentUser, db: DbSession
) -> WorkspaceDetail:
    return await service.update_workspace(db, workspace_id, user, data)


@router.get("/{workspace_id}/members")
async def list_members(
    workspace_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> list[MemberResponse]:
    return await service.list_members(db, workspace_id, user)


@router.patch("/{workspace_id}/members/{member_id}")
async def change_role(
    workspace_id: uuid.UUID,
    member_id: uuid.UUID,
    data: RoleUpdate,
    user: CurrentUser,
    db: DbSession,
) -> MemberResponse:
    return await service.change_role(db, workspace_id, user, member_id, data.role)


@router.delete("/{workspace_id}/members/{member_id}", status_code=status.HTTP_204_NO_CONTENT)
async def end_stay(
    workspace_id: uuid.UUID, member_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> None:
    if member_id == user.id:
        # Leaving would strand a demo visitor without a flat.
        await get_real_user(user)
    await service.end_stay(db, workspace_id, user, member_id)


@router.get("/{workspace_id}/history")
async def get_history(
    workspace_id: uuid.UUID,
    user: CurrentUser,
    db: DbSession,
    before: RowId | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> HistoryPage:
    return await service.get_history(db, workspace_id, user, before=before, limit=limit)


@router.patch("/{workspace_id}/membership", status_code=status.HTTP_204_NO_CONTENT)
async def update_membership(
    workspace_id: uuid.UUID, data: MembershipUpdate, user: CurrentUser, db: DbSession
) -> None:
    await service.set_hidden(db, workspace_id, user, data.hidden)
