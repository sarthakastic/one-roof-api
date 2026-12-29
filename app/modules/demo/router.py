from fastapi import APIRouter

from app.core.deps import CurrentUser, DbSession
from app.modules.demo import service
from app.modules.demo.schemas import DemoFlat

router = APIRouter(tags=["demo"])


@router.post("/demo")
async def open_demo(user: CurrentUser, db: DbSession) -> DemoFlat:
    return DemoFlat(workspace_id=await service.open_demo(db, user))
