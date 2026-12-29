"""Sends notifications to Telegram once they are saved, and only then.

notify() leaves them on the database session. A commit moves them to the request's outbox, a
rollback drops them, and DeliverToTelegram sends the outbox just before the response. Not after
it, because a serverless host may stop the process as soon as the response is out.
"""

import asyncio
import logging
from contextvars import ContextVar

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.notifications.models import Notification
from app.modules.telegram import client, links
from app.modules.telegram.buttons import for_notification
from app.modules.telegram.wording import describe
from app.modules.users.models import IntegrationProvider, UserIntegration

logger = logging.getLogger(__name__)

# The person who made the change waits for this, so it can't take long.
DELIVERY_SECONDS = 4
_KEY = "telegram"


_outbox: ContextVar[list[Notification] | None] = ContextVar("telegram_outbox", default=None)


def queue(db: AsyncSession, news: Notification) -> None:
    db.info.setdefault(_KEY, []).append(news)


@event.listens_for(Session, "after_commit")
def _saved(session: Session) -> None:
    news = session.info.pop(_KEY, [])
    if (outbox := _outbox.get()) is not None:
        outbox.extend(news)


@event.listens_for(Session, "after_rollback")
def _undone(session: Session) -> None:
    session.info.pop(_KEY, None)


class DeliverToTelegram:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not get_settings().telegram_bot_token:
            await self.app(scope, receive, send)
            return

        outbox: list[Notification] = []
        token = _outbox.set(outbox)

        async def send_after_delivery(message: Message) -> None:
            if message["type"] == "http.response.start" and outbox:
                news = outbox.copy()
                outbox.clear()
                await deliver(news)
            await send(message)

        try:
            await self.app(scope, receive, send_after_delivery)
        finally:
            _outbox.reset(token)


async def deliver(news: list[Notification]) -> None:
    """Best effort. The change is already saved and shows in the app, so nothing here may fail it."""
    try:
        async with asyncio.timeout(DELIVERY_SECONDS):
            await _deliver(news)
    except TimeoutError:
        logger.warning("Telegram took too long, so some updates weren't sent")
    except Exception as exc:
        # Not the message: it can quote what people typed.
        logger.error("Couldn't send updates to Telegram: %s", type(exc).__name__)


async def _deliver(news: list[Notification]) -> None:
    async with get_sessionmaker()() as db:
        rows = await db.execute(
            select(UserIntegration.user_id, UserIntegration.external_id).where(
                UserIntegration.provider == IntegrationProvider.telegram,
                UserIntegration.user_id.in_({n.user_id for n in news}),
            )
        )
        chats = {user_id: chat_id for user_id, chat_id in rows}
    # The connection is back before the slow part.
    mail = [
        client.message(chats[n.user_id], describe(n.action, n.data), *for_notification(n))
        for n in news
        if n.user_id in chats
    ]
    blocked = {chat for chat in await asyncio.gather(*(_send(m) for m in mail)) if chat}
    if blocked:
        async with get_sessionmaker()() as db:
            for user_id, chat_id in chats.items():
                if chat_id in blocked:
                    await links.disconnect(db, user_id)
            await db.commit()


async def _send(message: dict) -> str | None:
    """Returns the chat if it doesn't want messages any more."""
    try:
        await client.send(message)
    except client.TelegramError as exc:
        if exc.blocked:
            return message["chat_id"]
        logger.warning("Telegram didn't take an update: %s", exc)
    return None
