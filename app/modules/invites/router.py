import uuid

from fastapi import APIRouter, Depends, status

from app.core.deps import CurrentUser, DbSession, OptionalUser, RealUser
from app.modules.activity.limits import limit_changes
from app.modules.invites import service
from app.modules.invites.schemas import InvitePreview, InviteResponse, JoinResponse

router = APIRouter(tags=["invites"])


@router.get("/workspaces/{workspace_id}/invite")
async def get_invite(
    workspace_id: uuid.UUID, user: CurrentUser, db: DbSession
) -> InviteResponse | None:
    invite = await service.get_invite(db, workspace_id, user)
    return InviteResponse.model_validate(invite) if invite else None


@router.post("/workspaces/{workspace_id}/invite", dependencies=[Depends(limit_changes)])
async def create_invite(
    workspace_id: uuid.UUID, user: RealUser, db: DbSession
) -> InviteResponse:
    return InviteResponse.model_validate(await service.create_invite(db, workspace_id, user))


@router.delete("/workspaces/{workspace_id}/invite", status_code=status.HTTP_204_NO_CONTENT)
async def cancel_invite(workspace_id: uuid.UUID, user: CurrentUser, db: DbSession) -> None:
    await service.cancel_invite(db, workspace_id, user)


@router.get("/invites/{code}")
async def preview_invite(code: str, user: OptionalUser, db: DbSession) -> InvitePreview:
    return await service.preview_invite(db, code, user)


@router.post("/invites/{code}/join", dependencies=[Depends(limit_changes)])
async def join(code: str, user: RealUser, db: DbSession) -> JoinResponse:
    return await service.join(db, code, user)
