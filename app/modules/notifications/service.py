import uuid
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name
from app.modules.notifications.models import Notification
from app.modules.notifications.schemas import NotificationItem, NotificationPage, UnreadCount
from app.modules.telegram import outbox
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace


def notify(
    db: AsyncSession,
    *,
    workspace: Workspace,
    to: Iterable[uuid.UUID | None],
    actor: User,
    action: str,
    at: datetime,
    **data: Any,
) -> None:
    """Tell people about something, in the caller's transaction. Never the person who did it."""
    data = {"actor_name": display_name(actor), "workspace_name": workspace.name, **data}
    for user_id in set(to) - {None, actor.id}:
        db.add(
            Notification(
                user_id=user_id,
                workspace_id=workspace.id,
                action=action,
                data=data,
                created_at=at,
            )
        )
        outbox.queue(db, outbox.News(user_id, action, data))


async def list_notifications(
    db: AsyncSession, user: User, *, before: int | None, limit: int
) -> NotificationPage:
    query = select(Notification).where(Notification.user_id == user.id)
    if before is not None:
        query = query.where(Notification.id < before)
    rows = list(await db.scalars(query.order_by(Notification.id.desc()).limit(limit + 1)))
    items = rows[:limit]
    return NotificationPage(
        items=[NotificationItem.model_validate(n) for n in items],
        next_cursor=items[-1].id if len(rows) > limit else None,
    )


async def count_unread(db: AsyncSession, user: User) -> UnreadCount:
    count = await db.scalar(
        select(func.count()).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    )
    return UnreadCount(count=count)


async def mark_read(db: AsyncSession, user: User, up_to: int) -> UnreadCount:
    await db.execute(
        update(Notification)
        .where(
            Notification.user_id == user.id,
            Notification.id <= up_to,
            Notification.read_at.is_(None),
        )
        .values(read_at=datetime.now(timezone.utc))
    )
    await db.commit()
    return await count_unread(db, user)
