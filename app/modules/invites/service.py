import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activity.service import display_name, log_activity
from app.modules.invites.links import cancel_active_invite, get_active_invite
from app.modules.invites.models import WorkspaceInvite
from app.modules.invites.schemas import InvitePreview, JoinResponse
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace
from app.modules.workspaces.service import (
    add_member,
    latest_stay,
    lock_workspace,
    require_member,
)

INVITE_LIFETIME = timedelta(days=7)


# --- Managing the link (admins) ---------------------------------------------


async def get_invite(
    db: AsyncSession, workspace_id: uuid.UUID, user: User
) -> WorkspaceInvite | None:
    await require_member(db, workspace_id, user, admin=True)
    return await get_active_invite(db, workspace_id, datetime.now(timezone.utc))


async def create_invite(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> WorkspaceInvite:
    """A flat has one active link, so this returns the current one if it still works."""
    await require_member(db, workspace_id, user, admin=True)
    await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user, admin=True)
    now = datetime.now(timezone.utc)
    invite = await get_active_invite(db, workspace_id, now)
    if invite is None:
        invite = WorkspaceInvite(
            workspace_id=workspace_id,
            code=secrets.token_urlsafe(16),
            created_by=user.id,
            expires_at=now + INVITE_LIFETIME,
        )
        db.add(invite)
        # Never log the code: history outlives a person's stay.
        log_activity(db, workspace_id=workspace_id, actor=user, action="invite.created", at=now)
    await db.commit()
    return invite


async def cancel_invite(db: AsyncSession, workspace_id: uuid.UUID, user: User) -> None:
    await require_member(db, workspace_id, user, admin=True)
    await lock_workspace(db, workspace_id)
    await require_member(db, workspace_id, user, admin=True)
    now = datetime.now(timezone.utc)
    if await cancel_active_invite(db, workspace_id, now):
        log_activity(db, workspace_id=workspace_id, actor=user, action="invite.cancelled", at=now)
    await db.commit()


# --- Using the link ---------------------------------------------------------


async def _find(db: AsyncSession, code: str) -> WorkspaceInvite:
    # What token_urlsafe makes. Anything else can't be one of ours.
    invite = re.fullmatch(r"[A-Za-z0-9_-]{1,64}", code) and await db.scalar(
        select(WorkspaceInvite)
        .where(WorkspaceInvite.code == code)
        .execution_options(populate_existing=True)
    )
    if not invite:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This invite link isn't valid")
    return invite


def _check_usable(invite: WorkspaceInvite) -> None:
    if invite.cancelled_at is not None:
        raise HTTPException(status.HTTP_410_GONE, "This invite link was cancelled")
    if invite.expires_at <= datetime.now(timezone.utc):
        raise HTTPException(status.HTTP_410_GONE, "This invite link has expired")


async def _lives_there(db: AsyncSession, invite: WorkspaceInvite, user: User) -> bool:
    stay = await latest_stay(db, invite.workspace_id, user.id)
    return stay is not None and stay.left_at is None


async def preview_invite(db: AsyncSession, code: str, user: User | None) -> InvitePreview:
    invite = await _find(db, code)
    lives_there = user is not None and await _lives_there(db, invite, user)
    if not lives_there:
        _check_usable(invite)
    workspace = await db.get_one(Workspace, invite.workspace_id)
    inviter = await db.get_one(User, invite.created_by)
    return InvitePreview(
        workspace_name=workspace.name,
        inviter_name=display_name(inviter),
        workspace_id=workspace.id if lives_there else None,
    )


async def join(db: AsyncSession, code: str, user: User) -> JoinResponse:
    invite = await _find(db, code)
    workspace = await lock_workspace(db, invite.workspace_id)
    # Read again under the lock: the link may have just been cancelled.
    invite = await _find(db, code)
    if not await _lives_there(db, invite, user):
        _check_usable(invite)
        if user.needs_profile:
            # The history keeps names as they were, so there has to be one.
            raise HTTPException(status.HTTP_409_CONFLICT, "Add your name before joining")
        await add_member(db, workspace, user)
    await db.commit()
    return JoinResponse(workspace_id=invite.workspace_id)
