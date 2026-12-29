from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession
from app.modules.activity.models import ActivityLog
from app.modules.users.models import User


async def limit_changes(request: Request, user: CurrentUser, db: DbSession) -> None:
    if request.method not in ("GET", "DELETE"):
        await check_change_limit(db, user)


async def check_change_limit(db: AsyncSession, user: User) -> None:
    """Stop one account from filling the database.

    Every change that adds data is in the history, so counting a person's entries covers all of
    them. Removing things and leaving a flat always work.
    """
    changes = await db.scalar(
        select(func.count()).where(
            ActivityLog.actor_id == user.id,
            ActivityLog.created_at > datetime.now(timezone.utc) - timedelta(days=1),
        )
    )
    settings = get_settings()
    limit = settings.demo_change_limit if user.is_demo else settings.daily_change_limit
    if (changes or 0) >= limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "You've made a lot of changes today. Please try again tomorrow.",
        )
