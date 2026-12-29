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
from app.modules.telegram import client as telegram
from app.modules.telegram.models import TelegramChat, TelegramProposal
from app.modules.telegram.service import handle_update
from tests.conftest import FLAT, join
from tests.test_assistant import looks_up, reply, says
from tests.test_quick_add import URL
from tests.test_requests import day

BOT = "https://api.telegram.org/bot123:test-bot-token"


class Phone:
    """Someone's private chat with the bot."""

    numbers = itertools.count(100)

    def __init__(self, client, who, mock):
        self.client, self.who, self.mock = client, who, mock
        self.chat = {"id": next(self.numbers), "type": "private"}

    async def post(self, **body):
        r = await self.client.post(
            "/webhooks/telegram",
            json={"update_id": next(self.numbers), **body},
            headers={"X-Telegram-Bot-Api-Secret-Token": telegram.webhook_secret()},
        )
        assert r.status_code == 200, r.text
        return r.json()

    async def connect(self):
        code = (await self.who.call("POST", "/me/telegram/link"))["url"].split("=")[1]
        await self.say(f"/start {code}")
        return self

    async def say(self, text="", *answers, **extra):
        """`answers` are what the model says."""
        self.ai = self.mock.post(URL).mock(side_effect=list(answers))
        body = {"text": text} if text else {}
        return await self.post(message={"chat": self.chat, **body, **extra})

    async def tap(self, message, label):
        """Returns what the message turns into, or the alert."""
        data = next(
            b["callback_data"]
            for row in message["reply_markup"]["inline_keyboard"]
            for b in row
            if b["text"] == label
        )
        assert len(data) <= 64
        return await self.tap_data(data, message["text"])

    async def tap_data(self, data, text="Before"):
        shown = {"chat": self.chat, "message_id": 5, "text": text}
        return await self.post(callback_query={"id": "q", "data": data, "message": shown})

    def inbox(self):
        """News the bot sent by itself."""
        return [m for m in self._sent() if m["chat_id"] == str(self.chat["id"])]

    def _sent(self):
        route = self.mock.post(f"{BOT}/sendMessage")
        return [json.loads(c.request.content) for c in route.calls]


def labels(message):
    return [b["text"] for row in message["reply_markup"]["inline_keyboard"] for b in row if "url" not in b]


@pytest.fixture
def mock(monkeypatch):
    monkeypatch.setattr(get_settings(), "ai_assistant_daily_limit", 50)
    telegram._usernames.clear()
    with respx.mock(assert_all_called=False) as m:
        m.post(f"{BOT}/getMe").respond(json={"ok": True, "result": {"username": "FlatBot"}})
        for method in ("sendMessage", "sendChatAction", "answerCallbackQuery"):
            m.post(f"{BOT}/{method}").respond(json={"ok": True, "result": True})
        yield m


@pytest.fixture
async def home(flat, client, mock):
    """Both people have the bot."""
    flat_id, asha, rahul = flat
    a, r = await Phone(client, asha, mock).connect(), await Phone(client, rahul, mock).connect()
    return f"/workspaces/{flat_id}", a, r


async def add_chore(base, who, title, *people, repeat="once", start=0):
    body = {"title": title, "repeat": repeat, "start_date": day(start), "people": [p.id for p in people]}
    return await who.call("POST", f"{base}/chores", 201, json=body)


async def turns(base, who):
    return (await who.call("GET", f"{base}/chores"))["turns"]


# --- Buttons on news ----------------------------------------------------------


async def test_a_favor_from_start_to_finish(home):
    base, asha, rahul = home
    await asha.who.call("POST", f"{base}/requests", 201, json={"title": "Milk", "asked_id": rahul.who.id})
    [asked] = rahul.inbox()
    assert labels(asked) == ["Accept", "Decline"]
    accepted = await rahul.tap(asked, "Accept")
    assert accepted["method"] == "editMessageText"
    assert accepted["text"] == asked["text"] + "\n\n✓ You're helping with this."
    assert labels(accepted) == ["Done", "Can't do it"]
    # The other person hears about it at once.
    assert "Rahul will help with “Milk”" in asha.inbox()[-1]["text"]
    done = await rahul.tap(accepted, "Done")
    assert "Done. Thanks" in done["text"] and labels(done) == []
    [favor] = (await asha.who.call("GET", f"{base}/requests"))["requests"]
    assert favor["status"] == "done"
    actions = [i["action"] for i in (await asha.who.call("GET", f"{base}/history"))["items"]]
    assert actions[:2] == ["request.done", "request.accepted"]


async def test_someone_else_was_faster(home, client, mock, person):
    base, asha, rahul = home
    priya = await person("Priya")
    await join(base.split("/")[-1], priya)
    phone = await Phone(client, priya, mock).connect()
    await asha.who.call("POST", f"{base}/requests", 201, json={"title": "Milk"})
    await rahul.tap(rahul.inbox()[-1], "I'll help")
    late = await phone.tap(phone.inbox()[-1], "I'll help")
    assert late["text"].endswith("Rahul is already helping with this") and labels(late) == []


async def test_a_chore_you_were_given(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    await add_chore(base, asha.who, "Mop", rahul.who)
    bins, mop = rahul.inbox()
    assert (await rahul.tap(bins, "Done"))["text"].endswith("✓ Done. Nice work!")
    # Tapping twice is harmless.
    assert (await rahul.tap(bins, "Done"))["text"].endswith("✓ Done.")
    await rahul.tap(mop, "Can't do it")
    status = {t["status"]: t for t in await turns(base, asha.who)}
    assert status["done"]["closed_by"]["name"] == "Rahul"
    assert status["pending"]["assignee"] is None
    # It isn't Rahul's any more, so the old button can't finish it.
    assert "isn't yours any more" in (await rahul.tap(mop, "Done"))["text"]


@pytest.mark.parametrize("answer", ["I'll cover", "I can't"])
async def test_covering_for_someone_away(home, answer):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", asha.who, repeat="daily")
    trip = {"starts_on": day(1), "ends_on": day(2), "cover_chores": True}
    await asha.who.call("POST", f"{base}/availability/away", 201, json=trip)
    asked = rahul.inbox()[-1]
    assert "Can you cover Bins (2 turns)?" in asked["text"]
    after = await rahul.tap(asked, answer)
    away = [t for t in await turns(base, asha.who) if t["due_date"] in (day(1), day(2))]
    if answer == "I'll cover":
        assert "You're covering" in after["text"]
        assert [t["assignee"]["name"] for t in away] == ["Rahul", "Rahul"]
        assert "Rahul will cover Bins for you (2 turns)" in asha.inbox()[-1]["text"]
    else:
        assert [(t["assignee"], t["suggested"]) for t in away] == [(None, None)] * 2
    assert "already been sorted out" in (await rahul.tap(asked, answer))["text"]


async def test_made_up_and_other_peoples_buttons(home, client, mock, person):
    base, asha, rahul = home
    stranger = await Phone(client, await person("Eve"), mock).connect()
    await asha.who.call("POST", f"{base}/requests", 201, json={"title": "Milk", "asked_id": rahul.who.id})
    chore = await add_chore(base, asha.who, "Bins", rahul.who)
    [favor] = (await asha.who.call("GET", f"{base}/requests"))["requests"]
    favor_id, chore_id = uuid.UUID(favor["id"]).hex, uuid.UUID(chore["id"]).hex
    flat_id = uuid.UUID(base.split("/")[-1]).hex
    for data in (f"f:accept:{favor_id}", f"t:done:{chore_id}:{day()}", f"w:{flat_id}"):
        answer = await stranger.tap_data(data)
        assert "not found" in answer["text"].lower() and "Milk" not in answer["text"]
    notes = (await rahul.who.call("GET", "/notifications"))["items"]
    assert "only be answered" in (await stranger.tap_data(f"c:yes:{notes[0]['id']}"))["text"]
    for data in ("", "x", "f", "f:accept", "f:explode:1", "f:accept:zz", "t:done:1:2", "t:x:1:2", "c:yes:zz", "c:1:2:3:4", "p:yes:1"):
        answer = await rahul.tap_data(data)
        assert answer["method"] == "answerCallbackQuery" and answer["show_alert"], data
    assert (await asha.who.call("GET", f"{base}/requests"))["requests"][0]["status"] == "open"
    assert {t["status"] for t in await turns(base, asha.who)} == {"pending"}


async def test_the_daily_limit_covers_the_bot(home, monkeypatch):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    monkeypatch.setattr(get_settings(), "daily_change_limit", 0)
    alert = await rahul.tap(rahul.inbox()[-1], "Done")
    # The buttons stay, because it works again tomorrow.
    assert alert["method"] == "answerCallbackQuery" and "lot of changes" in alert["text"]


# --- Text and voice -------------------------------------------------------------


async def test_text_prepares_a_card_and_approve_saves_it(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Wash dishes", rahul.who)
    card = await rahul.say("bartan ho gaye", looks_up("move_chore", chore="Wash dishes", to="done"))
    assert card["text"] == "• Wash dishes (today): mark as done"
    assert labels(card) == ["Approve", "No"]
    assert {t["status"] for t in await turns(base, asha.who)} == {"pending"}

    saved = await rahul.tap(card, "Approve")
    assert saved["text"].endswith("✓ Saved.") and labels(saved) == []
    [turn] = await turns(base, asha.who)
    assert (turn["status"], turn["closed_by"]["name"]) == ("done", "Rahul")
    assert "already answered" in (await rahul.tap(card, "Approve"))["text"]


async def test_saying_no_changes_nothing(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    card = await rahul.say("kachra done", looks_up("move_chore", chore="Bins", to="done"))
    # Only the person who asked can answer it.
    assert "already answered" in (await asha.tap(card, "Approve"))["text"]
    assert "nothing was changed" in (await rahul.tap(card, "No"))["text"]
    assert {t["status"] for t in await turns(base, asha.who)} == {"pending"}
    async with get_sessionmaker()() as db:
        assert await db.scalar(select(func.count()).select_from(TelegramProposal)) == 0


async def test_several_changes_at_once(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    calls = [
        ("move_chore", {"chore": "Bins", "to": "doing"}),
        ("add_item", {"kind": "favor", "title": "Milk", "people": ["Asha"]}),
        ("add_item", {"kind": "chore", "title": "Mop", "repeat": "weekly", "weekdays": ["sat"], "people": ["me"], "date": day(1)}),
        ("add_item", {"kind": "event", "title": "Plumber", "date": day(1), "time": "16:00"}),
        ("add_item", {"kind": "away", "title": "Away", "date": day(2), "end_date": day(3)}),
    ]
    parts = [{"functionCall": {"id": str(i), "name": n, "args": a}} for i, (n, a) in enumerate(calls)]
    text = "kachra start, Asha ko bolo milk, every Saturday mop, plumber kal 4 baje, away for two days"
    card = await rahul.say(text, reply(*parts))
    async with get_sessionmaker()() as db:
        note = (await db.get_one(TelegramChat, uuid.UUID(rahul.who.id))).recent[-1]["text"]
    assert note.count("not approved yet") == 4 and note.count("can't be approved here") == 1
    assert "• Bins (today): you're starting it" in card["text"]
    assert "• New favor, “Milk”, asking Asha" in card["text"]
    assert "• New chore, “Mop”, for Rahul, every week on Sat, from tomorrow" in card["text"]
    assert "• New event, “Plumber”, tomorrow, 4:00 pm" in card["text"]
    assert "can't add this from here yet" in card["text"] and "ask for cover" in card["text"]

    # Someone else gets to one of them first. The rest are still saved.
    [turn] = await turns(base, asha.who)
    await asha.who.call("PATCH", f"{base}/chore-turns/{turn['id']}", json={"status": "done"})
    saved = await rahul.tap(card, "Approve all")
    assert "✗ This has changed since. Please ask again. (Bins)" in saved["text"]
    assert saved["text"].count("✓ Saved.") == 3
    board = await asha.who.call("GET", f"{base}/chores")
    assert {c["title"] for c in board["chores"]} == {"Bins", "Mop"}
    [favor] = (await asha.who.call("GET", f"{base}/requests"))["requests"]
    assert (favor["title"], favor["requester"]["name"], favor["asked"]["name"]) == ("Milk", "Rahul", "Asha")
    assert "Rahul asked you: “Milk”" in [m["text"].split("\n")[1] for m in asha.inbox()]


async def test_switching_what_was_prepared(home):
    base, asha, rahul = home
    item = {"kind": "favor", "title": "Fix the tap", "people": ["Asha"], "date": day(1), "time": "16:00"}
    card = await rahul.say("Asha ko bolo kal 4 baje tap fix kare", looks_up("add_item", **item))
    assert labels(card) == ["Approve", "No", "Make it a chore", "Make it an event"]

    chore = await rahul.tap(card, "Make it a chore")
    assert chore["method"] == "editMessageText"
    assert chore["text"] == "• New chore, “Fix the tap”, for Asha, tomorrow"
    assert labels(chore) == ["Approve", "No", "Make it a favor", "Make it an event"]
    event = await rahul.tap(chore, "Make it an event")
    assert event["text"] == "• New event, “Fix the tap”, tomorrow, 4:00 pm"
    # Back where it started, with the person and the time.
    assert (await rahul.tap(event, "Make it a favor"))["text"] == card["text"]
    assert (await asha.who.call("GET", f"{base}/requests"))["requests"] == []

    chore = await rahul.tap(card, "Make it a chore")
    async with get_sessionmaker()() as db:
        note = (await db.get_one(TelegramChat, uuid.UUID(rahul.who.id))).recent[-1]["text"]
    assert note == "[Card: New chore, “Fix the tap”, for Asha, tomorrow. not approved yet]"
    # Someone else's button does nothing.
    assert "already answered" in (await asha.tap(chore, "Make it an event"))["text"]
    assert (await rahul.tap(chore, "Approve"))["text"].endswith("✓ Saved.")
    board = await asha.who.call("GET", f"{base}/chores")
    [saved] = board["chores"]
    assert (saved["title"], saved["notes"], saved["people"][0]["name"]) == ("Fix the tap", "At 4:00 pm", "Asha")
    assert (await asha.who.call("GET", f"{base}/requests"))["requests"] == []
    assert "already answered" in (await rahul.tap(chore, "Make it an event"))["text"]


async def test_switching_one_of_several(home):
    base, asha, rahul = home
    calls = [
        {"kind": "favor", "title": "Milk"},
        {"kind": "event", "title": "Deep cleaning of the kitchen"},
    ]
    parts = [{"functionCall": {"id": str(i), "name": "add_item", "args": a}} for i, a in enumerate(calls)]
    card = await rahul.say("milk and deep cleaning", reply(*parts))
    assert "can't add this from here yet" in card["text"] and "needs a date" in card["text"]
    assert labels(card) == [
        "Approve", "No", "Milk → chore", "Milk → event", "Deep cleaning o… → chore", "Deep cleaning o… → favor",
    ]  # fmt: skip
    both = await rahul.tap(card, "Deep cleaning o… → chore")
    assert both["text"] == "• New favor, “Milk”, asking everyone\n• New chore, “Deep cleaning of the kitchen”, for anyone, today"
    assert labels(both)[0] == "Approve all"
    assert (await rahul.tap(both, "Approve all"))["text"].count("✓ Saved.") == 2


async def test_made_up_switches(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    card = await rahul.say("bins done", looks_up("move_chore", chore="Bins", to="done"))
    id_ = card["reply_markup"]["inline_keyboard"][0][0]["callback_data"].split(":")[2]
    for data in (f"p:event:{id_}:0", f"p:event:{id_}:7", f"p:event:{id_}:-1", f"p:away:{id_}:0", f"p:event:{id_}:x"):
        assert "doesn't work any more" in (await rahul.tap_data(data))["text"], data


async def test_questions_get_an_answer_and_the_chat_is_remembered_briefly(home):
    base, asha, rahul = home
    answer = await rahul.say("who is home?", says("Everyone is home."))
    assert answer["text"] == "Everyone is home." and labels(answer) == []

    await add_chore(base, asha.who, "Bins", rahul.who)
    card = await rahul.say("bins done", looks_up("move_chore", chore="Bins", to="done"))
    await rahul.tap(card, "No")
    await rahul.say("why?", says("You said no."))
    sent = json.loads(rahul.ai.calls.last.request.content)["contents"]
    said = [c["parts"][0]["text"] for c in sent]
    assert said == [
        "who is home?",
        "Everyone is home.",
        "bins done",
        "[Card: Bins (today): mark as done. turned down]",
        "why?",
    ]

    async with get_sessionmaker()() as db:
        old = datetime.now(timezone.utc) - timedelta(minutes=16)
        await db.execute(update(TelegramChat).values(recent_at=old))
        await db.commit()
    # Anyone's message clears everyone's old ones.
    await asha.say("hi", says("Hi!"))
    async with get_sessionmaker()() as db:
        assert (await db.get_one(TelegramChat, uuid.UUID(rahul.who.id))).recent == []


async def test_replying_to_news_says_what_it_is_about(home):
    base, asha, rahul = home
    news = {"text": "Sunrise 402\nAsha gave you the chore Bins", "from": {"is_bot": True}}
    await rahul.say("ho gaya", says("ok"), reply_to_message=news)
    contents = json.loads(rahul.ai.calls.last.request.content)["contents"]
    assert news["text"] in json.dumps([c["parts"][0]["text"] for c in contents], ensure_ascii=False).replace("\\n", "\n")
    assert contents[-1]["parts"][0]["text"] == "ho gaya"


VOICE = {"file_id": "abc", "duration": 4}


def recording(mock, content=b"OggS", size=4):
    file = {"file_path": "voice/1.oga", "file_size": size}
    mock.post(f"{BOT}/getFile").respond(json={"ok": True, "result": file})
    return mock.get("https://api.telegram.org/file/bot123:test-bot-token/voice/1.oga").respond(content=content)


async def test_a_voice_note(home, mock, caplog):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    recording(mock)
    caplog.set_level(logging.DEBUG)
    card = await rahul.say(
        "",
        reply({"text": json.dumps({"text": "kachra nikal diya"})}),
        looks_up("move_chore", chore="Bins", to="done"),
        voice=VOICE,
    )
    assert card["text"] == "You said: “kachra nikal diya”\n\n• Bins (today): mark as done"
    audio = json.loads(rahul.ai.calls[0].request.content)["contents"][0]["parts"][0]["inlineData"]
    assert audio["mimeType"] == "audio/ogg"
    await rahul.tap(card, "Approve")
    assert [t["status"] for t in await turns(base, asha.who)] == ["done"]
    assert "kachra nikal diya" not in caplog.text


async def test_voice_notes_that_cant_be_used(home, mock):
    _, _, rahul = home
    file = recording(mock)
    empty = reply({"text": json.dumps({"text": ""})})
    assert "couldn't hear" in (await rahul.say("", empty, voice=VOICE))["text"]
    assert "keep it short" in (await rahul.say("", voice=VOICE | {"duration": 61}))["text"]
    file.respond(500)
    assert "send it again" in (await rahul.say("", voice=VOICE))["text"]
    recording(mock, size=3_000_000)
    assert "send it again" in (await rahul.say("", voice=VOICE))["text"]
    assert rahul.ai.call_count == 1


async def test_things_that_go_wrong(home, monkeypatch):
    _, _, rahul = home
    assert "text or a voice note" in (await rahul.say("", sticker={}))["text"]
    assert "keep it short" in (await rahul.say("a" * 301))["text"]
    assert "didn't work this time" in (await rahul.say("hi", httpx.Response(400)))["text"]
    monkeypatch.setattr(get_settings(), "ai_assistant_daily_limit", 0)
    assert "daily limit" in (await rahul.say("hi"))["text"]


async def test_telegram_repeating_itself(home, client):
    _, _, rahul = home
    rahul.ai = rahul.mock.post(URL).mock(side_effect=[says("Hello."), says("Again.")])
    body = {"update_id": 7, "message": {"chat": rahul.chat, "text": "hi"}}
    headers = {"X-Telegram-Bot-Api-Secret-Token": telegram.webhook_secret()}
    first, second = [
        (await client.post("/webhooks/telegram", json=body, headers=headers)).json() for _ in range(2)
    ]
    assert first["text"] == "Hello." and second == {}


# --- Which flat -----------------------------------------------------------------


async def test_people_in_two_flats_pick_one(home):
    base, asha, rahul = home
    other = await rahul.who.call("POST", "/workspaces", 201, json=FLAT | {"name": "Beach house"})
    ask = await rahul.say("bartan ho gaye")
    assert labels(ask) == ["Sunrise 402", "Beach house"]
    assert "about Beach house now" in (await rahul.tap(ask, "Beach house"))["text"]
    answer = await rahul.say("add plumber tomorrow", looks_up("add_item", kind="event", title="Plumber", date=day(1)))
    assert answer["text"].startswith("Beach house\n• New event, “Plumber”")
    await rahul.tap(answer, "Approve")
    history = await rahul.who.call("GET", f"/workspaces/{other['id']}/history")
    assert history["items"][0]["action"] == "event.added"
    assert labels(await rahul.say("/flat")) == ["Sunrise 402", "Beach house"]


async def test_leaving_a_flat_ends_access(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    given = rahul.inbox()[-1]
    card = await rahul.say("bins done", looks_up("move_chore", chore="Bins", to="done"))
    await asha.who.call("DELETE", f"{base}/members/{rahul.who.id}", 204)
    assert "no longer in this flat" in (await rahul.tap(card, "Approve"))["text"]
    assert "no longer in this flat" in (await rahul.tap(given, "Done"))["text"]
    assert "not in a flat yet" in (await rahul.say("hi"))["text"]
    assert {t["status"] for t in await turns(base, asha.who)} == {"pending"}


async def test_disconnecting_forgets_the_chat(home):
    base, asha, rahul = home
    await add_chore(base, asha.who, "Bins", rahul.who)
    card = await rahul.say("bins done", looks_up("move_chore", chore="Bins", to="done"))
    await rahul.say("/stop")
    async with get_sessionmaker()() as db:
        mine = uuid.UUID(rahul.who.id)
        for model in (TelegramChat, TelegramProposal):
            assert await db.scalar(select(func.count()).where(model.user_id == mine)) == 0
        assert await handle_update(db, {"update_id": 1}) is None
    assert "isn't connected any more" in (await rahul.tap(card, "Approve"))["text"]
