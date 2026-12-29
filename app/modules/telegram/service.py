import hashlib
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.modules.activity.service import display_name
from app.modules.telegram import chats, client, links
from app.modules.telegram.models import TelegramLinkCode
from app.modules.telegram.schemas import TelegramLink, TelegramStatus
from app.modules.telegram.taps import handle_tap
from app.modules.users.models import IntegrationProvider, User, UserIntegration

logger = logging.getLogger(__name__)

LINK_LIFETIME = timedelta(minutes=10)

HOW_TO_CONNECT = "To connect, open My account in One Roof and tap Connect Telegram."
EXPIRED = "This link has expired or was already used. " + HOW_TO_CONNECT
STOPPED = "Disconnected. You won't get any more updates here."
HELP = """\
Tell me in English or Hinglish, by text or voice note:
• bartan ho gaye
• kachra Rahul ko de do
• what do I have to do today?
• ask everyone to buy milk

I show you a card first, and nothing changes until you tap Approve.

/flat picks the flat your messages are about
/stop disconnects this chat"""


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def _mine(user: User) -> Any:
    return (
        UserIntegration.user_id == user.id,
        UserIntegration.provider == IntegrationProvider.telegram,
    )


async def get_status(db: AsyncSession, user: User) -> TelegramStatus:
    found = await db.scalar(select(UserIntegration.id).where(*_mine(user)))
    return TelegramStatus(
        available=bool(get_settings().telegram_bot_token) and not user.is_demo, connected=found is not None
    )


async def create_link(db: AsyncSession, user: User) -> TelegramLink:
    if not get_settings().telegram_bot_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Telegram isn't set up yet")
    try:
        username = await client.bot_username()
    except client.TelegramError as exc:
        logger.error("Couldn't look up the Telegram bot: %s", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Can't reach Telegram right now. Please try again."
        )
    code = secrets.token_urlsafe(24)
    values = {"code_hash": _hash(code), "expires_at": datetime.now(timezone.utc) + LINK_LIFETIME}
    await db.execute(
        insert(TelegramLinkCode)
        .values(user_id=user.id, **values)
        .on_conflict_do_update(index_elements=["user_id"], set_=values)
    )
    await db.commit()
    return TelegramLink(url=f"https://t.me/{username}?start={code}")


async def disconnect(db: AsyncSession, user: User) -> None:
    await links.disconnect(db, user.id)
    await db.commit()


async def handle_update(db: AsyncSession, update: dict[str, Any]) -> dict[str, Any] | None:
    """Act on what someone sent the bot. Returns the answer, if any, with the method to call."""
    if tap := update.get("callback_query"):
        return await handle_tap(db, tap)
    sent = update.get("message") or {}
    chat = sent.get("chat") or {}
    # In a group, everyone would see one person's updates.
    if chat.get("type") != "private":
        return None
    chat_id, text = str(chat["id"]), (sent.get("text") or "").strip()
    if match := re.fullmatch(r"/start(?:\s+(\S+))?", text):
        reply = await _connect(db, chat_id, match[1]) if match[1] else await _greet(db, chat_id)
        return client.message(chat_id, reply)
    user = await links.owner(db, chat_id)
    if user is None:
        return client.message(chat_id, HOW_TO_CONNECT)
    if text == "/stop":
        await disconnect(db, user)
        return client.message(chat_id, STOPPED)
    if text == "/flat":
        return chats.ask_which_flat(chat_id, await chats.flats_of(db, user.id))
    if text.startswith("/"):
        return client.message(chat_id, HELP)
    return await chats.hear(db, user, chat_id, sent, update.get("update_id"))


async def _connect(db: AsyncSession, chat_id: str, code: str) -> str:
    # Deleting it is what makes it work only once, even if two chats try together.
    user_id = await db.scalar(
        delete(TelegramLinkCode)
        .where(
            TelegramLinkCode.code_hash == _hash(code),
            TelegramLinkCode.expires_at > datetime.now(timezone.utc),
        )
        .returning(TelegramLinkCode.user_id)
    )
    user = await db.get(User, user_id) if user_id else None
    if user is None or user.deleted_at is not None:
        await db.rollback()
        # Tapping Start twice, or Telegram repeating itself, shouldn't look like a failure.
        return await _greet(db, chat_id) if await links.owner(db, chat_id) else EXPIRED

    # One chat per account and one account per chat. The newest wins.
    await links.disconnect(db, user.id)
    if previous := await links.owner(db, chat_id):
        await links.disconnect(db, previous.id)
    now = datetime.now(timezone.utc)
    await db.execute(
        insert(UserIntegration).values(
            user_id=user.id,
            provider=IntegrationProvider.telegram,
            external_id=chat_id,
            verified_at=now,
            opted_in_at=now,
        )
    )
    await db.commit()
    return _connected(user)


async def _greet(db: AsyncSession, chat_id: str) -> str:
    owner = await links.owner(db, chat_id)
    return _connected(owner) if owner else "Welcome to One Roof! " + HOW_TO_CONNECT


def _connected(user: User) -> str:
    # The name matters: it shows if someone was tricked into opening another person's link.
    return (
        f"Connected to {display_name(user)}'s One Roof account. You'll get your chores, favors "
        "and flat news here. You can also tell me things, like “bartan ho gaye”. Send /help for more."
    )
