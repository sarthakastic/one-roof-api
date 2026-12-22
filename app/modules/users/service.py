import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.users.models import IntegrationProvider, User, UserIntegration
from app.modules.users.schemas import MeResponse, MeUpdate, WhatsAppStatus

LAST_SEEN_THROTTLE = timedelta(minutes=5)


async def provision_user(db: AsyncSession, user_id: uuid.UUID, phone: str) -> User:
    """Create or sync the app user for a verified Supabase identity.

    Every Supabase login is a WhatsApp OTP, so the phone and the WhatsApp
    integration are verified as soon as the user exists.
    """
    now = datetime.now(timezone.utc)
    user = await db.get(User, user_id)
    if user is None:
        # The first page after login sends several requests at once. Let one create the user
        # while the others wait, then look again.
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(str(user_id), 0))))
        user = await db.get(User, user_id)

    if user is None:
        user = User(id=user_id, phone=phone, phone_verified_at=now, last_seen_at=now)
        db.add(user)
        await db.flush()
    else:
        if user.phone != phone:
            user.phone = phone
            user.phone_verified_at = now
        if user.phone_verified_at is None:
            user.phone_verified_at = now
        if user.last_seen_at is None or now - user.last_seen_at > LAST_SEEN_THROTTLE:
            user.last_seen_at = now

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
        name=user.name,
        avatar_url=user.avatar_url,
        needs_profile=user.needs_profile,
        whatsapp=WhatsAppStatus(
            verified_at=whatsapp.verified_at if whatsapp else None,
            opted_in=bool(whatsapp and whatsapp.opted_in_at and not whatsapp.opted_out_at),
        ),
    )
