import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import IntegrationProvider, User, UserIntegration
from app.modules.users.schemas import MeResponse, MeUpdate, WhatsAppStatus

LAST_SEEN_THROTTLE = timedelta(minutes=5)


class AccountDeletedError(Exception):
    """The login token outlived the account it belongs to."""


async def provision_user(
    db: AsyncSession,
    user_id: uuid.UUID,
    *,
    phone: str | None = None,
    email: str | None = None,
    is_demo: bool = False,
) -> User:
    """Create or sync the app user for a verified Supabase identity.

    Google logins bring an email and WhatsApp logins bring a phone. Someone who connects
    both keeps the same id, so their flats and history stay with them.
    """
    now = datetime.now(timezone.utc)
    user = await db.get(User, user_id)
    if user is None:
        # The first page after login sends several requests at once. Let one create the user
        # while the others wait, then look again.
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 0))))
        user = await db.get(User, user_id)

    if user is not None and user.deleted_at is not None:
        raise AccountDeletedError

    if user is None:
        user = User(id=user_id, is_demo=is_demo, last_seen_at=now)
        db.add(user)
        await db.flush()
        await db.refresh(user, ["integrations"])
    elif user.last_seen_at is None or now - user.last_seen_at > LAST_SEEN_THROTTLE:
        user.last_seen_at = now

    # A token without one of these doesn't mean it was removed, so never clear them.
    if email and user.email != email:
        user.email = email
    if phone:
        if user.phone != phone or user.phone_verified_at is None:
            user.phone = phone
            user.phone_verified_at = now
        await _sync_whatsapp_integration(db, user, now)
    await db.commit()
    return user


async def _sync_whatsapp_integration(db: AsyncSession, user: User, now: datetime) -> None:
    integration = await db.scalar(
        select(UserIntegration).where(
            UserIntegration.user_id == user.id,
            UserIntegration.provider == IntegrationProvider.whatsapp,
        )
    )
    if integration is None:
        db.add(
            UserIntegration(
                user_id=user.id,
                provider=IntegrationProvider.whatsapp,
                external_id=user.phone,
                verified_at=now,
                opted_in_at=now,
            )
        )
        await db.flush()
        await db.refresh(user, ["integrations"])
    elif integration.external_id != user.phone:
        integration.external_id = user.phone
        integration.verified_at = now


async def update_profile(db: AsyncSession, user: User, data: MeUpdate) -> User:
    changes = data.model_dump(exclude_unset=True)
    if "name" in changes:
        user.name = changes["name"]
    if "avatar_url" in changes:
        user.avatar_url = str(changes["avatar_url"]) if changes["avatar_url"] else None
    await db.commit()
    await db.refresh(user)
    return user


def to_me_response(user: User) -> MeResponse:
    whatsapp = next(
        (i for i in user.integrations if i.provider == IntegrationProvider.whatsapp), None
    )
    return MeResponse(
        id=user.id,
        phone=user.phone,
        email=user.email,
        name=user.name,
        avatar_url=user.avatar_url,
        needs_profile=user.needs_profile,
        is_demo=user.is_demo,
        whatsapp=WhatsAppStatus(
            verified_at=whatsapp.verified_at if whatsapp else None,
            opted_in=bool(whatsapp and whatsapp.opted_in_at and not whatsapp.opted_out_at),
        ),
    )
