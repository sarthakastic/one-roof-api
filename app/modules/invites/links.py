"""Invite lookups shared with the workspaces module. Must not import its service."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.invites.models import WorkspaceInvite


async def get_active_invite(
    db: AsyncSession, workspace_id: uuid.UUID, now: datetime
) -> WorkspaceInvite | None:
    return await db.scalar(
        select(WorkspaceInvite).where(
            WorkspaceInvite.workspace_id == workspace_id,
            WorkspaceInvite.cancelled_at.is_(None),
            WorkspaceInvite.expires_at > now,
        )
    )


async def cancel_active_invite(db: AsyncSession, workspace_id: uuid.UUID, now: datetime) -> bool:
    """Returns whether there was a link to cancel. The caller holds the workspace lock and commits."""
    invite = await get_active_invite(db, workspace_id, now)
    if invite is None:
        return False
    invite.cancelled_at = now
    return True
