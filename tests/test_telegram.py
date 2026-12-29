import itertools
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
import respx
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.notifications.models import Notification
from app.modules.telegram import client as telegram
from app.modules.telegram import outbox
from app.modules.telegram.models import TelegramLinkCode
from app.modules.telegram.wording import describe
from app.modules.users.models import User, UserIntegration

BOT = "https://api.telegram.org/bot123:test-bot-token"


@pytest.fixture(autouse=True)
def bot():
    telegram._usernames.clear()
    with respx.mock(assert_all_called=False) as mock:
        mock.delete(url__startswith="https://test-project.supabase.co/").respond(json={})
        mock.post(f"{BOT}/getMe").respond(json={"ok": True, "result": {"username": "FlatBot"}})
        for method in ("sendChatAction", "answerCallbackQuery"):
            mock.post(f"{BOT}/{method}").respond(json={"ok": True, "result": True})
        yield mock.post(f"{BOT}/sendMessage").respond(json={"ok": True, "result": {}})


@pytest.fixture
def say(client):
    """Send the bot something, the way Telegram passes it on."""
    numbers = itertools.count(1)

    async def send(text, chat=77, kind="private", secret=None):
        r = await client.post(
            "/webhooks/telegram",
            json={"update_id": next(numbers), "message": {"chat": {"id": chat, "type": kind}, "text": text}},
            headers={"X-Telegram-Bot-Api-Secret-Token": secret or telegram.webhook_secret()},
        )
        assert r.status_code == 200, r.text
        return r.json()

    return send


async def code_for(who):
    url = (await who.call("POST", "/me/telegram/link"))["url"]
    address, code = url.split("?start=")
    assert address == "https://t.me/FlatBot"
    return code


async def connect(who, say, chat=77):
    return await say(f"/start {await code_for(who)}", chat)


async def connected(who):
    return (await who.call("GET", "/me/telegram"))["connected"]


async def ask(who, flat_id, title="Buy milk", expect=201):
    return await who.call(
        "POST", f"/workspaces/{flat_id}/requests", expect, json={"title": title}
    )


def sent(bot):
    return [json.loads(c.request.content) for c in bot.calls]


async def test_connecting_then_hearing_news(flat, say, bot):
    flat_id, asha, rahul = flat
    assert await rahul.call("GET", "/me/telegram") == {"available": True, "connected": False}
    reply = await connect(rahul, say)
    assert (reply["method"], reply["chat_id"]) == ("sendMessage", "77")
    assert reply["text"].startswith("Connected to Rahul's One Roof account")
    assert await connected(rahul) and not await connected(asha)

    await ask(asha, flat_id)
    [message] = sent(bot)
    assert message["chat_id"] == "77"
    assert message["text"] == "Sunrise 402\nAsha needs a hand: “Buy milk”"
    [[helping], [link]] = message["reply_markup"]["inline_keyboard"]
    assert helping["text"] == "I'll help"
    assert link["url"] == "https://flat.example"
    # Asha isn't connected, and nobody hears about what they did themselves.
    await ask(rahul, flat_id)
    assert len(bot.calls) == 1


async def test_a_code_works_once(flat, say):
    _, asha, rahul = flat
    code = await code_for(rahul)
    await say(f"/start {code}")
    assert "expired or was already used" in (await say(f"/start {code}", chat=88))["text"]
    # The same chat tapping Start again is fine.
    assert "Connected to Rahul" in (await say(f"/start {code}"))["text"]


async def test_old_and_replaced_codes_do_nothing(flat, say):
    _, asha, rahul = flat
    first, second = await code_for(rahul), await code_for(rahul)
    assert "expired" in (await say(f"/start {first}"))["text"]
    async with get_sessionmaker()() as db:
        assert second not in (await db.scalars(select(TelegramLinkCode.code_hash))).all()
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.execute(update(TelegramLinkCode).values(expires_at=past))
        await db.commit()
    assert "expired" in (await say(f"/start {second}"))["text"]
    assert not await connected(rahul)


async def test_the_newest_connection_wins(flat, say):
    _, asha, rahul = flat
    await connect(rahul, say, chat=77)
    await connect(rahul, say, chat=88)
    assert "To connect" in (await say("hi", chat=77))["text"]
    await connect(asha, say, chat=88)
    assert (await connected(asha), await connected(rahul)) == (True, False)


@pytest.mark.parametrize("how", ["bot", "app"])
async def test_disconnecting(flat, say, bot, how):
    flat_id, asha, rahul = flat
    await connect(rahul, say)
    unused = await code_for(rahul) if how == "app" else "x"
    if how == "bot":
        assert "Disconnected" in (await say("/stop"))["text"]
    else:
        await rahul.call("DELETE", "/me/telegram", 204)
    assert "expired" in (await say(f"/start {unused}"))["text"]
    assert not await connected(rahul)
    await ask(asha, flat_id)
    assert not bot.called


async def test_other_messages(flat, say):
    _, _, rahul = flat
    assert "Welcome" in (await say("/start"))["text"]
    code = await code_for(rahul)
    # Not in a group, where everyone would read them.
    assert await say(f"/start {code}", chat=-5, kind="group") == {}
    assert not await connected(rahul)
    await say(f"/start {code}")
    assert "bartan ho gaye" in (await say("/help"))["text"]


async def test_webhook_needs_the_secret(client, monkeypatch):
    for secret in ("", "wrong", "é"):
        headers = {"X-Telegram-Bot-Api-Secret-Token": secret.encode()}
        assert (await client.post("/webhooks/telegram", json={}, headers=headers)).status_code == 401
    headers = {"X-Telegram-Bot-Api-Secret-Token": telegram.webhook_secret()}
    assert (await client.post("/webhooks/telegram", content="{", headers=headers)).status_code == 400
    assert (await client.post("/webhooks/telegram", json={}, headers=headers)).json() == {}
    # With no bot, the secret would be made from nothing and easy to work out.
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "")
    headers = {"X-Telegram-Bot-Api-Secret-Token": telegram.webhook_secret()}
    assert (await client.post("/webhooks/telegram", json={}, headers=headers)).status_code == 401


@pytest.mark.parametrize(
    "failure", [httpx.ConnectTimeout("slow"), httpx.Response(502, text="<html>"), RuntimeError("bug")]
)
async def test_telegram_trouble_never_breaks_the_app(flat, say, bot, failure, caplog):
    flat_id, asha, rahul = flat
    await connect(rahul, say)
    bot.mock(side_effect=[failure])
    caplog.set_level(logging.DEBUG, logger="app")
    await ask(asha, flat_id)
    assert (await rahul.call("GET", "/notifications/unread"))["count"] == 1
    assert await connected(rahul)
    assert "test-bot-token" not in caplog.text


async def test_the_token_stays_out_of_the_log():
    assert not logging.getLogger("httpx").isEnabledFor(logging.INFO)


async def test_slow_telegram_is_cut_short(flat, say, bot, monkeypatch):
    import asyncio

    flat_id, asha, rahul = flat
    await connect(rahul, say)

    async def hang(_):
        await asyncio.sleep(30)

    bot.mock(side_effect=hang)
    monkeypatch.setattr(outbox, "DELIVERY_SECONDS", 0.05)
    await asyncio.wait_for(ask(asha, flat_id), 5)


async def test_blocking_the_bot_disconnects(flat, say, bot):
    flat_id, asha, rahul = flat
    await connect(rahul, say)
    body = {"ok": False, "error_code": 403, "description": "Forbidden: bot was blocked by the user"}
    bot.respond(403, json=body)
    await ask(asha, flat_id)
    assert not await connected(rahul)


async def test_only_saved_news_is_sent(flat, say, bot):
    flat_id, asha, rahul = flat
    await connect(rahul, say)
    news = Notification(user_id=uuid.UUID(rahul.id), action="x", data={})
    box: list = []
    token = outbox._outbox.set(box)
    try:
        async with get_sessionmaker()() as db:
            await db.scalar(select(func.count()).select_from(Notification))
            outbox.queue(db, news)
            await db.rollback()
            await db.commit()
            assert box == []
            await db.scalar(select(func.count()).select_from(Notification))
            outbox.queue(db, news)
            assert box == []
            await db.commit()
        assert box == [news]
    finally:
        outbox._outbox.reset(token)


async def test_off_without_a_token(flat, bot, monkeypatch):
    flat_id, asha, rahul = flat
    monkeypatch.setattr(get_settings(), "telegram_bot_token", "")
    assert (await rahul.call("GET", "/me/telegram"))["available"] is False
    await rahul.call("POST", "/me/telegram/link", 503)
    await ask(asha, flat_id)
    assert not bot.called


async def test_deleting_an_account_forgets_telegram(flat, say):
    _, _, rahul = flat
    await connect(rahul, say)
    code = await code_for(rahul)
    await rahul.call("DELETE", "/me", 204)
    async with get_sessionmaker()() as db:
        for model in (TelegramLinkCode, UserIntegration):
            mine = select(model).where(model.user_id == uuid.UUID(rahul.id))
            left = (await db.scalars(mine)).all()
            # Test people also have a phone.
            assert [i for i in left if getattr(i, "provider", "") != "whatsapp"] == []
        assert (await db.get_one(User, uuid.UUID(rahul.id))).deleted_at
    assert "expired" in (await say(f"/start {code}"))["text"]


def test_wording():
    flat = {"actor_name": "Asha", "workspace_name": "Home"}

    def line(action, **data):
        return describe(action, flat | data).removeprefix("Home\n")

    when = {"date": "2027-01-03", "time": "17:05"}
    assert line("event.added", title="Party", **when) == "Asha added “Party” for Sun, 3 Jan, 5:05 pm"
    assert line("event.cancelled", title="Party", date="2027-01-03", time=None) == (
        "Asha cancelled “Party” (Sun, 3 Jan)"
    )
    changes = {"title": "Lunch", "old_title": "Party", "changes": ["title", "time", "notes"]}
    assert line("event.updated", **changes, date="2027-01-03", time="00:30") == (
        "Asha renamed “Party” to “Lunch”, moved it to Sun, 3 Jan, 12:30 am and changed the notes for it"
    )
    assert line("chore.given", title="Bins", due_date="2027-01-03") == (
        "Asha gave you the chore Bins, due Sun, 3 Jan"
    )
    assert line("chore.cover_asked", titles=["Bins", "Mop"], count=3) == (
        "Asha will be away. Can you cover Bins and Mop (3 turns)?"
    )
    assert line("something.new") == "Something changed in Home"


def test_every_notification_has_its_own_words():
    """The website's list is the reference, so a new one can't be forgotten here."""
    import pathlib
    import re

    website = pathlib.Path(__file__).parents[2] / "planner-client/src/lib/notifications.ts"
    if not website.exists():
        pytest.skip("The website lives in another repository")
    full = {"title": "T", "titles": ["T"], "date": "2027-01-03", "changes": ["date"]}
    data = {"actor_name": "Asha", "workspace_name": "Home", "member_name": "Rahul"} | full
    for action in re.findall(r'case "([\w.]+)":', website.read_text()):
        assert "Something changed" not in describe(action, data), action
