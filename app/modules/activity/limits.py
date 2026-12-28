from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, Request, status
from sqlalchemy import func, select

from app.core.config import get_settings
from app.core.deps import CurrentUser, DbSession
from app.modules.activity.models import ActivityLog


async def limit_changes(request: Request, user: CurrentUser, db: DbSession) -> None:
    """Stop one account from filling the database.

    Every change that adds data is in the history, so counting a person's entries covers all of
    them. Removing things and leaving a flat always work.
    """
    if request.method in ("GET", "DELETE"):
        return
    changes = await db.scalar(
        select(func.count()).where(
            ActivityLog.actor_id == user.id,
            ActivityLog.created_at > datetime.now(timezone.utc) - timedelta(days=1),
        )
    )
    if (changes or 0) >= get_settings().daily_change_limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "You've made a lot of changes today. Please try again tomorrow.",
        )
