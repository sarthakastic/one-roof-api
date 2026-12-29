"""What happens when someone taps a button."""

import datetime as dt
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any, NamedTuple

from fastapi import HTTPException, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_sessionmaker
from app.modules.activity.limits import check_change_limit
from app.modules.ai.schemas import DraftKind, DraftProposal
from app.modules.ai.switch import KINDS, can_switch, switch
from app.modules.chores.models import Chore, ChoreTurn, TurnStatus
from app.modules.chores.schemas import CoverAnswer, TurnUpdate
from app.modules.chores.service import answer_cover, update_turn
from app.modules.notifications.models import Notification
from app.modules.requests.models import FavorRequest
from app.modules.requests.schemas import RequestAction, RequestChange
from app.modules.requests.service import change_request
from app.modules.telegram import cards, chats, client
from app.modules.telegram.buttons import Row, helping, keyboard
from app.modules.telegram.links import owner
from app.modules.telegram.models import TelegramProposal
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace
from app.modules.workspaces.service import require_member

logger = logging.getLogger(__name__)

ANSWERED = "This was already answered, or is too old. Please ask again."
PROPOSAL_LIFETIME = timedelta(days=1)
# Trying again won't help, so the buttons go.
FINAL = (status.HTTP_403_FORBIDDEN, status.HTTP_404_NOT_FOUND, status.HTTP_409_CONFLICT)


class Result(NamedTuple):
    text: str
    rows: list[Row] = []
    # The part of the message this takes the place of. Otherwise it's added at the end.
    instead_of: str | None = None


def _gone(what: str) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, what)


async def handle_tap(db: AsyncSession, tap: dict[str, Any]) -> dict[str, Any] | None:
    """Adds what happened to the message, and swaps its buttons."""
    message = tap.get("message") or {}
    chat = message.get("chat") or {}
    if chat.get("type") != "private":
        return None
    chat_id = str(chat["id"])
    user = await owner(db, chat_id)
    if user is None:
        return _alert(tap, "This chat isn't connected any more. Connect it in My account.")

    kind, *rest = str(tap.get("data") or "").split(":")
    try:
        if kind not in _TAPS:
            raise ValueError
        result = await _TAPS[kind](db, user, *rest)
    except (ValueError, TypeError):
        # Made by an older version of the bot, or not by us at all.
        return _alert(tap, "This button doesn't work any more.")
    except HTTPException as problem:
        await db.rollback()
        if problem.status_code not in FINAL:
            return _alert(tap, str(problem.detail))
        result = Result(str(problem.detail))

    try:
        # Stops the button from looking busy.
        await client.call("answerCallbackQuery", callback_query_id=tap["id"])
    except client.TelegramError as exc:
        logger.warning("Couldn't answer a tap: %s", exc)
    # Telegram leaves the text out when the message is very old.
    if not (before := message.get("text")):
        return client.message(chat_id, result.text, *result.rows)
    return {
        "method": "editMessageText",
        "chat_id": chat_id,
        "message_id": message["message_id"],
        "text": _with_result(before, result)[-client.MAX_TEXT :],
        "link_preview_options": {"is_disabled": True},
        "reply_markup": keyboard(*result.rows),
    }


def _with_result(before: str, result: Result) -> str:
    if result.instead_of and result.instead_of in before:
        # The last one, because the person's own words come before the cards.
        start, _, end = before.rpartition(result.instead_of)
        return f"{start}{result.text}{end}"
    return f"{before}\n\n{result.text}"


def _alert(tap: dict[str, Any], text: str) -> dict[str, Any]:
    return {
        "method": "answerCallbackQuery",
        "callback_query_id": tap["id"],
        "text": text[:200],
        "show_alert": True,
    }


async def _favor(db: AsyncSession, user: User, action: str, request_id: str) -> Result:
    wanted, id_ = RequestAction(action), uuid.UUID(request_id)
    workspace_id = await db.scalar(select(FavorRequest.workspace_id).where(FavorRequest.id == id_))
    if workspace_id is None:
        raise _gone("This favor no longer exists.")
    await check_change_limit(db, user)
    await change_request(db, workspace_id, user, id_, RequestChange(action=wanted))
    return {
        RequestAction.accept: Result("✓ You're helping with this.", [helping(id_)]),
        RequestAction.decline: Result("✓ You said you can't. Everyone else can offer now."),
        RequestAction.release: Result("✓ Okay, everyone else can offer now."),
        RequestAction.done: Result("✓ Done. Thanks for helping!"),
    }.get(wanted, Result("✓ Saved."))


async def _turn(db: AsyncSession, user: User, action: str, chore_id: str, date: str) -> Result:
    due = dt.date.fromisoformat(date)
    if action not in ("done", "leave"):
        raise ValueError
    turn = await db.scalar(
        select(ChoreTurn).where(ChoreTurn.chore_id == uuid.UUID(chore_id), ChoreTurn.due_date == due)
    )
    if turn is None:
        raise _gone("This chore has changed. Check it in One Roof.")
    # Before anything about it is said, including whose it is.
    await require_member(db, turn.workspace_id, user)
    if turn.status is TurnStatus.done and turn.closed_by == user.id and action == "done":
        return Result("✓ Done.")
    if turn.assignee_id != user.id:
        raise HTTPException(status.HTTP_409_CONFLICT, "This isn't yours any more. Check it in One Roof.")
    await check_change_limit(db, user)
    if action == "done":
        await update_turn(db, turn.workspace_id, user, turn.id, TurnUpdate(status=TurnStatus.done))
        return Result("✓ Done. Nice work!")
    await update_turn(db, turn.workspace_id, user, turn.id, TurnUpdate(assignee_id=None))
    return Result("✓ Okay, it's open for anyone to do now.")


async def _cover(db: AsyncSession, user: User, answer: str, notification_id: str) -> Result:
    if answer not in ("yes", "no"):
        raise ValueError
    # Only their own notification, and only the turns it was about.
    asked = await db.scalar(
        select(Notification).where(
            Notification.id == int(notification_id),
            Notification.user_id == user.id,
            Notification.action == "chore.cover_asked",
        )
    )
    if asked is None or "away_id" not in asked.data:
        raise _gone("This can only be answered in One Roof.")
    turns = await db.scalars(
        select(ChoreTurn.id)
        .join(Chore, Chore.id == ChoreTurn.chore_id)
        .where(
            ChoreTurn.workspace_id == asked.workspace_id,
            ChoreTurn.suggested_id == user.id,
            ChoreTurn.assignee_id.is_(None),
            ChoreTurn.covering_for_id == uuid.UUID(asked.data["away_id"]),
            ChoreTurn.due_date.between(
                dt.date.fromisoformat(asked.data["first"]), dt.date.fromisoformat(asked.data["last"])
            ),
            Chore.id.in_([uuid.UUID(i) for i in asked.data["chore_ids"]]),
            Chore.archived_at.is_(None),
        )
    )
    turn_ids = list(turns)
    if not turn_ids:
        raise HTTPException(status.HTTP_409_CONFLICT, "This has already been sorted out.")
    await check_change_limit(db, user)
    cover = CoverAnswer(turn_ids=turn_ids, accept=answer == "yes")
    await answer_cover(db, asked.workspace_id, user, cover)
    if answer == "yes":
        return Result("✓ You're covering. Thanks!")
    return Result("✓ Okay, I'll ask someone else.")


async def _proposal(
    db: AsyncSession, user: User, answer: str, proposal_id: str, index: str | None = None
) -> Result:
    if index is not None:
        return await _switch(db, user, DraftKind(answer), uuid.UUID(proposal_id), int(index))
    if answer not in ("yes", "no"):
        raise ValueError
    if answer == "yes":
        await check_change_limit(db, user)
    # Deleting it is what makes a double tap save things only once.
    taken = (
        await db.execute(
            delete(TelegramProposal)
            .where(
                TelegramProposal.id == uuid.UUID(proposal_id),
                TelegramProposal.user_id == user.id,
                TelegramProposal.created_at > datetime.now(timezone.utc) - PROPOSAL_LIFETIME,
            )
            .returning(TelegramProposal.workspace_id, TelegramProposal.proposals)
        )
    ).first()
    if taken is None:
        raise _gone(ANSWERED)
    outcome = "approved and saved" if answer == "yes" else "turned down"
    await chats.settle_cards(db, user.id, outcome)
    await db.commit()
    if answer == "no":
        return Result("Okay, nothing was changed.")

    proposals = cards.ready(cards.PROPOSALS.validate_python(taken.proposals))
    lines = [await _save(user.id, taken.workspace_id, p) for p in proposals]
    if len(lines) == 1:
        return Result(lines[0])
    names = [getattr(p, "title", None) or (p.request if p.type == "favor" else p.draft).title for p in proposals]
    return Result("\n".join(f"{line} ({name})" for line, name in zip(lines, names)))


async def _switch(
    db: AsyncSession, user: User, to: DraftKind, proposal_id: uuid.UUID, index: int
) -> Result:
    """Make a prepared favor a chore, and so on. It still has to be approved."""
    asked = await db.scalar(
        select(TelegramProposal)
        .where(
            TelegramProposal.id == proposal_id,
            TelegramProposal.user_id == user.id,
            TelegramProposal.created_at > datetime.now(timezone.utc) - PROPOSAL_LIFETIME,
        )
        .with_for_update()
    )
    if asked is None:
        raise _gone(ANSWERED)
    today = chats.today_in(await db.get_one(Workspace, asked.workspace_id))
    old = cards.PROPOSALS.validate_python(asked.proposals)
    if to not in KINDS or not 0 <= index < len(old):
        raise ValueError
    card = old[index]
    if not isinstance(card, DraftProposal) or not can_switch(card.draft):
        raise ValueError
    new = [*old]
    new[index] = switch(card, to, user.id, today)
    asked.proposals = cards.PROPOSALS.dump_python(new, mode="json")
    await chats.rewrite_card(db, user.id, cards.to_note(card, today), cards.to_note(new[index], today))
    await db.commit()
    return Result(cards.to_text(new, today), cards.to_rows(new, proposal_id), cards.to_text(old, today))


async def _save(user_id: uuid.UUID, workspace_id: uuid.UUID, proposal: Any) -> str:
    """Each in its own session, so one that can't be saved doesn't stop the others."""
    async with get_sessionmaker()() as db:
        user = await db.get_one(User, user_id)
        workspace = await db.get_one(Workspace, workspace_id)
        try:
            news = await cards.save(db, workspace_id, user, proposal, chats.today_in(workspace))
        except HTTPException as problem:
            return f"✗ {problem.detail}"
    return f"✓ {news or 'Saved'}."


async def _flat(db: AsyncSession, user: User, workspace_id: str) -> Result:
    id_ = uuid.UUID(workspace_id)
    await require_member(db, id_, user)
    await chats.choose_flat(db, user.id, id_)
    name = (await db.get_one(Workspace, id_)).name
    return Result(f"✓ Your messages are about {name} now. Send /flat to change it.")


_TAPS: dict[str, Callable[..., Awaitable[Result]]] = {
    "f": _favor,
    "t": _turn,
    "c": _cover,
    "p": _proposal,
    "w": _flat,
}
