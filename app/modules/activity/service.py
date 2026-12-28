import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.models import ActivityLog
from app.modules.users.models import User


def display_name(user: User) -> str:
    if user.deleted_at is not None:
        return "Former flatmate"
    return user.name or "Someone"


def log_activity(
    db: AsyncSession,
    *,
    workspace_id: uuid.UUID,
    actor: User,
    action: str,
    at: datetime,
    **data: Any,
) -> None:
    """Add a history entry to the caller's transaction. Never put addresses or phones in `data`."""
    db.add(
        ActivityLog(
            workspace_id=workspace_id,
            actor_id=actor.id,
            action=action,
            data={"actor_name": display_name(actor), **data},
            created_at=at,
        )
    )


async def list_activity(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    until: datetime | None,
    before_id: int | None,
    limit: int,
) -> tuple[list[ActivityLog], int | None]:
    """Newest first. `until` is the cut-off for people who no longer live in the flat."""
    query = select(ActivityLog).where(ActivityLog.workspace_id == workspace_id)
    if until is not None:
        query = query.where(ActivityLog.created_at <= until)
    if before_id is not None:
        query = query.where(ActivityLog.id < before_id)
    rows = list(await db.scalars(query.order_by(ActivityLog.id.desc()).limit(limit + 1)))
    items = rows[:limit]
    return items, items[-1].id if len(rows) > limit else None
