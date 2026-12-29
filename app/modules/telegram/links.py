"""Whose chat is whose. Imports nothing that sends notifications, because sending them needs this."""

import uuid

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.telegram.models import TelegramChat, TelegramLinkCode, TelegramProposal
from app.modules.users.models import IntegrationProvider, User, UserIntegration


async def owner(db: AsyncSession, chat_id: str) -> User | None:
    return await db.scalar(
        select(User)
        .join(UserIntegration)
        .where(
            UserIntegration.provider == IntegrationProvider.telegram,
            UserIntegration.external_id == chat_id,
        )
    )


async def forget_chat(db: AsyncSession, user_id: uuid.UUID) -> None:
    """What the bot remembers about someone, and any unused link."""
    for model in (TelegramLinkCode, TelegramChat, TelegramProposal):
        await db.execute(delete(model).where(model.user_id == user_id))


async def disconnect(db: AsyncSession, user_id: uuid.UUID) -> None:
    """The caller commits."""
    await db.execute(
        delete(UserIntegration).where(
            UserIntegration.user_id == user_id,
            UserIntegration.provider == IntegrationProvider.telegram,
        )
    )
    await forget_chat(db, user_id)
