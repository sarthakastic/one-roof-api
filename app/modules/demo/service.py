import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.demo.sample import build_flat
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace, WorkspaceMember

# Any fixed number: it only has to differ from other locks.
_DAILY_LOCK = 7_340_211


async def open_demo(db: AsyncSession, user: User) -> uuid.UUID:
    """The visitor's own sample flat, made the first time they ask for it."""
    if not user.is_demo:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "You're already logged in")

    # One at a time, so a double tap can't make two flats and the daily limit holds.
    await db.execute(select(func.pg_advisory_xact_lock(_DAILY_LOCK)))
    mine = await db.scalar(
        select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
    )
    if mine is not None:
        return mine

    now = datetime.now(timezone.utc)
    made_today = await db.scalar(
        select(func.count())
        .select_from(Workspace)
        .join(User, User.id == Workspace.created_by)
        .where(User.is_demo, Workspace.created_at > now - timedelta(days=1))
    )
    if (made_today or 0) >= get_settings().demo_daily_limit:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "The demo is very busy today. Please try again tomorrow.",
        )
    workspace = await build_flat(db, user, now)
    await db.commit()
    return workspace.id
