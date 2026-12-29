from fastapi import APIRouter, status

from app.core.deps import CurrentUser, DbSession, RealUser
from app.modules.users.deletion import delete_account
from app.modules.users.schemas import MeResponse, MeUpdate
from app.modules.users.service import to_me_response, update_profile

router = APIRouter(prefix="/me", tags=["users"])


@router.get("", response_model=MeResponse)
async def get_me(user: CurrentUser) -> MeResponse:
    return to_me_response(user)


@router.patch("", response_model=MeResponse)
async def patch_me(data: MeUpdate, user: CurrentUser, db: DbSession) -> MeResponse:
    user = await update_profile(db, user, data)
    return to_me_response(user)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
async def delete_me(user: RealUser, db: DbSession) -> None:
    await delete_account(db, user)
