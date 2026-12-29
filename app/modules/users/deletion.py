import logging
import uuid
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException, status
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.availability.models import AwayPeriod
from app.modules.telegram.models import TelegramLinkCode
from app.modules.users.models import User
from app.modules.whatsapp.models import WhatsAppMessageLog
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.modules.workspaces.service import end_stay_uncommitted

logger = logging.getLogger(__name__)


async def delete_account(db: AsyncSession, user: User) -> None:
    """Leave every flat, erase personal details and remove the login.

    The flats' history belongs to everyone who lived there, so it stays, including the
    names in it. The user row stays too, with nothing personal left in it.
    """
    if not get_settings().supabase_secret_key:
        # Without it the login would survive, and lead to an account that no longer exists.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Deleting accounts isn't set up yet"
        )

    # Always in the same order, so two people leaving at once can't block each other.
    flats = list(
        await db.scalars(
            select(WorkspaceMember.workspace_id)
            .where(WorkspaceMember.user_id == user.id, WorkspaceMember.left_at.is_(None))
            .order_by(WorkspaceMember.workspace_id)
        )
    )
    for workspace_id in flats:
        await end_stay_uncommitted(db, workspace_id, user, user.id)
    await db.flush()

    # Nobody lives in an archived flat, so nobody needs its address.
    await db.execute(
        update(Workspace)
        .where(
            Workspace.archived_at.is_not(None),
            Workspace.id.in_(
                select(WorkspaceMember.workspace_id).where(WorkspaceMember.user_id == user.id)
            ),
        )
        .values(address=None)
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        update(AwayPeriod)
        .where(AwayPeriod.user_id == user.id)
        .values(note=None)
        .execution_options(synchronize_session=False)
    )
    if user.phone:
        await db.execute(
            update(WhatsAppMessageLog)
            .where(WhatsAppMessageLog.to_phone == user.phone)
            .values(to_phone="deleted")
            .execution_options(synchronize_session=False)
        )
    await db.execute(delete(TelegramLinkCode).where(TelegramLinkCode.user_id == user.id))
    user.integrations.clear()
    user.name = user.email = user.phone = user.phone_verified_at = user.avatar_url = None
    user.deleted_at = datetime.now(timezone.utc)
    await db.flush()

    # Last, so a failure here undoes everything above and the person can try again.
    await _delete_login(user.id)
    await db.commit()


async def _delete_login(user_id: uuid.UUID) -> None:
    settings = get_settings()
    key = settings.supabase_secret_key
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            response = await client.delete(
                f"{settings.supabase_issuer}/admin/users/{user_id}",
                headers={"apikey": key, "Authorization": f"Bearer {key}"},
            )
        # Not found means an earlier try got this far.
        if response.status_code != status.HTTP_404_NOT_FOUND:
            response.raise_for_status()
    except httpx.HTTPError as exc:
        logger.error("Could not delete a Supabase login: %s", type(exc).__name__)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY,
            "We couldn't delete your account. Nothing was changed, so please try again.",
        ) from exc
