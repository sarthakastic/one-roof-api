from typing import Annotated

from fastapi import APIRouter, Query

from app.core.deps import CurrentUser, DbSession
from app.core.ids import RowId
from app.modules.notifications import service
from app.modules.notifications.schemas import MarkRead, NotificationPage, UnreadCount

router = APIRouter(prefix="/notifications", tags=["notifications"])


@router.get("")
async def list_notifications(
    user: CurrentUser,
    db: DbSession,
    before: RowId | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
) -> NotificationPage:
    return await service.list_notifications(db, user, before=before, limit=limit)


@router.get("/unread")
async def count_unread(user: CurrentUser, db: DbSession) -> UnreadCount:
    return await service.count_unread(db, user)


@router.post("/read")
async def mark_read(data: MarkRead, user: CurrentUser, db: DbSession) -> UnreadCount:
    return await service.mark_read(db, user, data.up_to)
