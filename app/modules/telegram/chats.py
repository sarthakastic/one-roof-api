"""Messages and voice notes. The assistant reads them, and prepares cards to approve."""

import asyncio
import datetime as dt
import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.ai.provider import Audio
from app.modules.ai.schemas import AssistantAnswer, AssistantInput, ChatMessage
from app.modules.ai.service import ask_assistant, transcribe
from app.modules.telegram import cards, client
from app.modules.telegram.buttons import button
from app.modules.telegram.models import TelegramChat, TelegramProposal
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace, WorkspaceMember

logger = logging.getLogger(__name__)

# Long enough for "no, give it to Priya", and no longer.
REMEMBER_FOR = timedelta(minutes=15)
REMEMBERED = 6
MAX_VOICE_SECONDS = 60
MAX_VOICE_BYTES = 2_000_000
# The same as the text box in the app.
MAX_QUESTION = 300
WAITING = "not approved yet"

NO_FLAT = "You're not in a flat yet. Open One Roof to create or join one."
NOT_WORDS = "Send me a text or a voice note, like “bartan ho gaye” or “what's due today?”"
TOO_LONG = "That's a bit long for me. Please keep it short."
NOT_HEARD = "I couldn't hear any words in that. Please try again."


def today_in(workspace: Workspace) -> dt.date:
    return datetime.now(ZoneInfo(workspace.timezone)).date()


async def choose_flat(db: AsyncSession, user_id: uuid.UUID, workspace_id: uuid.UUID) -> None:
    values = {"workspace_id": workspace_id, "recent": [], "recent_at": None}
    await db.execute(
        insert(TelegramChat)
        .values(user_id=user_id, **values)
        .on_conflict_do_update(index_elements=["user_id"], set_=values)
    )
    await db.commit()


async def flats_of(db: AsyncSession, user_id: uuid.UUID) -> list[Workspace]:
    return list(
        await db.scalars(
            select(Workspace)
            .join(WorkspaceMember, WorkspaceMember.workspace_id == Workspace.id)
            .where(
                WorkspaceMember.user_id == user_id,
                WorkspaceMember.left_at.is_(None),
                Workspace.archived_at.is_(None),
            )
            .order_by(WorkspaceMember.joined_at)
        )
    )


def ask_which_flat(chat_id: str, flats: list[Workspace], then: str = "") -> dict[str, Any]:
    if not flats:
        return client.message(chat_id, NO_FLAT)
    rows = [[button(flat.name, "w", flat.id)] for flat in flats]
    return client.message(chat_id, f"Which flat are your messages about?{then}", *rows)


async def hear(
    db: AsyncSession, user: User, chat_id: str, sent: dict[str, Any], update_id: int | None
) -> dict[str, Any] | None:
    user_id = user.id
    if not await _first_time(db, user_id, update_id):
        return None
    await _forget_old(db)
    chat = await db.get_one(TelegramChat, user_id, populate_existing=True)
    flats = await flats_of(db, user_id)
    flat = flats[0] if len(flats) == 1 else next((f for f in flats if f.id == chat.workspace_id), None)
    recent = list(chat.recent)
    await db.commit()
    if flat is None:
        return ask_which_flat(chat_id, flats, " Pick one, then send that again.")

    voice, text = sent.get("voice"), " ".join((sent.get("text") or "").split())
    if not voice and not text:
        return client.message(chat_id, NOT_WORDS)
    if len(text) > MAX_QUESTION or (voice and voice.get("duration", 0) > MAX_VOICE_SECONDS):
        return client.message(chat_id, TOO_LONG)

    typing = asyncio.create_task(_show_typing(chat_id))
    heard = ""
    try:
        if voice:
            recording = await client.download(voice["file_id"], MAX_VOICE_BYTES)
            text = (await transcribe(db, flat.id, user, Audio(recording, "audio/ogg"))).text
            if not text:
                return client.message(chat_id, NOT_HEARD)
            # So a misheard word is easy to spot before approving anything.
            heard = f"You said: “{text}”\n\n"
        chat_so_far = _with_reply(recent, sent.get("reply_to_message") or {})
        question = ChatMessage(role="user", text=text)
        data = AssistantInput(messages=[*chat_so_far, question])
        answer = await ask_assistant(db, flat.id, user, data)
    except HTTPException as problem:
        return client.message(chat_id, f"{heard}{problem.detail}")
    except client.TelegramError as exc:
        logger.warning("Couldn't fetch a voice note: %s", exc)
        return client.message(chat_id, "I couldn't get that voice note. Please send it again.")
    finally:
        await typing

    where = f"{flat.name}\n" if len(flats) > 1 else ""
    return await _reply(db, user_id, flat.id, chat_id, where + heard, recent, text, answer)


async def _reply(
    db: AsyncSession,
    user_id: uuid.UUID,
    workspace_id: uuid.UUID,
    chat_id: str,
    before: str,
    recent: list[dict[str, str]],
    question: str,
    answer: AssistantAnswer,
) -> dict[str, Any]:
    ready = [p for p in answer.proposals if not cards.missing(p)]
    unfinished = [p for p in answer.proposals if cards.missing(p)]
    lines = [f"• {cards.describe(p, answer.today)}" for p in ready]
    parts = [answer.text, "\n".join(lines)]
    parts += [f"I can't add this from here yet:\n• {cards.describe(p, answer.today)}\n{cards.missing(p)}" for p in unfinished]
    rows = []
    now = datetime.now(timezone.utc)
    if ready:
        proposal = TelegramProposal(
            id=uuid.uuid4(),
            user_id=user_id,
            workspace_id=workspace_id,
            proposals=cards.PROPOSALS.dump_python(ready, mode="json"),
            created_at=now,
        )
        db.add(proposal)
        label = "Approve" if len(ready) == 1 else "Approve all"
        rows = [[button(label, "p", "yes", proposal.id), button("No", "p", "no", proposal.id)]]

    # The assistant knows this way of writing cards from the app's own chat.
    notes = [f"[Card: {cards.describe(p, answer.today)}. {WAITING}]" for p in ready]
    notes += [
        f"[Not a card, so it can't be approved here: {cards.describe(p, answer.today)}. "
        f"{cards.missing(p)}]"
        for p in unfinished
    ]
    said = "\n".join(filter(None, [answer.text, *notes])) or "(nothing)"
    latest = [
        *recent,
        {"role": "user", "text": question},
        {"role": "assistant", "text": said[:2000]},
    ]
    await db.execute(
        update(TelegramChat)
        .where(TelegramChat.user_id == user_id)
        .values(recent=latest[-REMEMBERED:], recent_at=now)
    )
    await db.commit()
    return client.message(chat_id, before + "\n\n".join(filter(None, parts)), *rows)


def _with_reply(recent: list[dict[str, str]], replied_to: dict[str, Any]) -> list[ChatMessage]:
    """The chat so far. "Ho gaya" as a reply to an update is about that update."""
    chat = [ChatMessage(**m) for m in recent]
    quoted = (replied_to.get("text") or "").strip()[:500]
    if quoted and (replied_to.get("from") or {}).get("is_bot"):
        chat.append(ChatMessage(role="assistant", text=quoted))
    return chat


async def settle_cards(db: AsyncSession, user_id: uuid.UUID, outcome: str) -> None:
    """Lets the assistant know what became of its cards. The caller commits."""
    chat = await db.get(TelegramChat, user_id, populate_existing=True, with_for_update=True)
    if chat:
        chat.recent = [m | {"text": m["text"].replace(WAITING, outcome)} for m in chat.recent]


async def _first_time(db: AsyncSession, user_id: uuid.UUID, update_id: int | None) -> bool:
    """Notes the message, unless it was already handled."""
    noted = await db.scalar(
        insert(TelegramChat)
        .values(user_id=user_id, last_update_id=update_id)
        .on_conflict_do_update(
            index_elements=["user_id"],
            set_={"last_update_id": update_id},
            where=TelegramChat.last_update_id.is_distinct_from(update_id),
        )
        .returning(TelegramChat.user_id)
    )
    await db.commit()
    return noted is not None


async def _forget_old(db: AsyncSession) -> None:
    """Everyone's, because nothing here runs on a timer."""
    now = datetime.now(timezone.utc)
    await db.execute(
        update(TelegramChat)
        .where(TelegramChat.recent_at < now - REMEMBER_FOR)
        .values(recent=[], recent_at=None)
        .execution_options(synchronize_session=False)
    )
    await db.execute(
        delete(TelegramProposal)
        .where(TelegramProposal.created_at < now - timedelta(days=1))
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def _show_typing(chat_id: str) -> None:
    try:
        await client.call("sendChatAction", chat_id=chat_id, action="typing")
    except client.TelegramError:
        pass
