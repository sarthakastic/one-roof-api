import json

import httpx
import pytest
import respx
from sqlalchemy import select

from app.core.db import get_sessionmaker
from app.models.registry import AiCall
from tests.conftest import join
from tests.test_assistant import Chat, looks_up, reply, says
from tests.test_quick_add import URL
from tests.test_requests import day


class Flat:
    def __init__(self, flat):
        self.id, self.asha, self.rahul = flat
        self.base = f"/workspaces/{self.id}"
        self.chat = Chat(self.id, self.asha)

    async def chore(self, title, *people, repeat="daily", start=0):
        body = {"title": title, "repeat": repeat, "start_date": day(start), "people": [p.id for p in people]}
        return await self.asha.call("POST", f"{self.base}/chores", 201, json=body)

    async def favor(self, who, title, to=None):
        return await who.call("POST", f"{self.base}/requests", 201, json={"title": title, "asked_id": to and to.id})

    async def turns(self, title):
        board = await self.asha.call("GET", f"{self.base}/chores")
        ids = {c["id"] for c in board["chores"] if c["title"] == title}
        return [t for t in board["turns"] if t["chore_id"] in ids]

    async def approve(self, proposal, who=None, expect=200):
        """What the browser does when a chore card is approved."""
        body = {"assignee_id": (proposal["assignee"] or {}).get("user_id")} if proposal["give"] else {"status": proposal["status"]}
        return await (who or self.asha).call("PATCH", f"{self.base}/chore-turns/{proposal['turn']['id']}", expect, json=body)

    async def propose(self, name, who=None, text="do it", **args):
        """A change that can be prepared needs only one request to the model."""
        body = await self.chat.ask(looks_up(name, **args), who=who, messages=[{"role": "user", "text": text}])
        [proposal] = body["proposals"]
        return proposal

    async def refuse(self, name, who=None, **args):
        """The model is told why, and explains it."""
        body = await self.chat.ask(looks_up(name, **args), says("Sorry."), who=who)
        assert (body["proposals"], body["text"]) == ([], "Sorry.")
        [part] = self.chat.sent[1]["contents"][-1]["parts"]
        return part["functionResponse"]["response"]["result"]["error"]


@pytest.fixture
def home(flat, monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "ai_assistant_daily_limit", 100)
    return Flat(flat)


async def test_nothing_is_saved_until_it_is_approved(home):
    await home.chore("Wash the dishes", home.asha)
    proposal = await home.propose("move_chore", chore="dishes", to="done")
    assert (proposal["type"], proposal["title"], proposal["to"]) == ("turn", "Wash the dishes", "done")
    assert proposal["turn"]["due_date"] == day()
    assert (await home.turns("Wash the dishes"))[0]["status"] == "pending"
    saved = await home.approve(proposal)
    assert (saved["status"], saved["closed_by"]["name"]) == ("done", "Asha")


async def test_moving_through_the_board(home):
    await home.chore("Dishes", home.rahul)
    for to, status in (("doing", "doing"), ("todo", "pending"), ("done", "done"), ("todo", "pending"), ("skipped", "skipped")):
        proposal = await home.propose("move_chore", chore="Dishes", to=to)
        assert (proposal["turn"]["due_date"], proposal["status"]) == (day(), status)
        await home.approve(proposal)


async def test_pulling_forward_and_putting_back(home):
    await home.chore("Bins", home.asha, start=2)
    pulled = await home.propose("move_chore", chore="bins", to="todo")
    assert (pulled["turn"]["due_date"], pulled["status"]) == (day(2), "todo")
    await home.approve(pulled)
    back = await home.propose("move_chore", chore="bins", to="upcoming")
    assert (back["turn"]["due_date"], back["status"]) == (day(2), "pending")


async def test_saying_it_twice_does_not_finish_tomorrows(home):
    await home.chore("Dishes", home.asha)
    await home.approve(await home.propose("move_chore", chore="dishes", to="done"))
    assert "already in done" in await home.refuse("move_chore", chore="dishes", to="done")
    # Unless they say which day.
    tomorrow = await home.propose("move_chore", chore="dishes", to="done", date=day(1))
    assert tomorrow["turn"]["due_date"] == day(1)


async def test_a_chore_done_early_is_the_next_one(home):
    await home.chore("Bathroom", home.asha, repeat="once", start=3)
    assert (await home.propose("move_chore", chore="bathroom", to="done"))["turn"]["due_date"] == day(3)


async def test_moves_that_make_no_sense(home):
    await home.chore("Wash the dishes", home.asha)
    await home.chore("Wash the car", home.asha)
    assert "can't go back" in await home.refuse("move_chore", chore="wash the dishes", to="upcoming", date=day())
    assert "Several chores match" in await home.refuse("move_chore", chore="wash", to="done")
    # The model gets the titles, so it can work out that "bartan" means the dishes.
    unknown = await home.refuse("move_chore", chore="bartan", to="done")
    assert "Wash the dishes; Wash the car" in unknown
    assert "no turn on 2020-01-01" in await home.refuse("move_chore", chore="car", to="done", date="2020-01-01")
    assert "has to be" in await home.refuse("move_chore", chore="car", to="bin")


async def test_a_second_try_after_a_miss(home):
    await home.chore("Wash the dishes", home.asha)
    body = await home.chat.ask(
        looks_up("move_chore", chore="bartan", to="done"),
        looks_up("move_chore", chore="Wash the dishes", to="done"),
    )
    assert [p["title"] for p in body["proposals"]] == ["Wash the dishes"]


async def test_giving_a_chore_away(home, person):
    await home.chore("Dishes", home.asha)
    proposal = await home.propose("give_chore", chore="dishes", person="rahul")
    assert (proposal["give"], proposal["assignee"]["name"], proposal["to"]) == (True, "Rahul", None)
    assert (await home.approve(proposal))["assignee"]["name"] == "Rahul"
    assert "already Rahul's" in await home.refuse("give_chore", chore="dishes", person="Rahul", date=day())
    mine = await home.propose("give_chore", chore="dishes", person="me")
    assert mine["assignee"]["name"] == "Asha"
    anyone = await home.propose("give_chore", chore="dishes", person="anyone")
    assert (anyone["give"], anyone["assignee"]) == (True, None)
    assert "Asha, Rahul" in await home.refuse("give_chore", chore="dishes", person="Vikram")
    await join(home.id, await person("Rahul Verma"))
    assert "Asha, Rahul, Rahul Verma" in await home.refuse("give_chore", chore="dishes", person="Rahull")


async def test_favors(home):
    milk = await home.favor(home.rahul, "Buy milk")
    await home.favor(home.asha, "Fix my chair")
    accept = await home.propose("change_favor", favor="milk", action="accept")
    assert (accept["type"], accept["request"]["id"], accept["action"]) == ("favor", milk["id"], "accept")
    await home.asha.call("PATCH", f"{home.base}/requests/{milk['id']}", json={"action": "accept"})
    assert (await home.propose("change_favor", favor="milk", action="done"))["action"] == "done"
    assert (await home.propose("change_favor", favor="chair", action="cancel"))["action"] == "cancel"
    assert "nobody has taken it on" in await home.refuse("change_favor", favor="chair", action="done")
    assert "asked by Asha" in await home.refuse("change_favor", favor="chair", action="cancel", who=home.rahul)
    assert "has to be" in await home.refuse("change_favor", favor="chair", action="delete")


async def test_adding_something_new(home):
    favor = await home.propose(
        "add_item", kind="favor", title="Doodh le aana", people=["Rahul"], time="18:00", text="Rahul ko bolo 6 baje doodh le aaye"
    )
    assert (favor["type"], favor["draft"]["title"], favor["draft"]["time"]) == ("draft", "Doodh le aana", "18:00:00")
    assert favor["people"] == [{"user_id": home.rahul.id, "name": "Rahul"}]
    chore = await home.propose("add_item", kind="chore", title="Mop", repeat="weekly", weekdays=["sun"])
    assert (chore["draft"]["repeat"], chore["draft"]["weekdays"]) == ("weekly", [6])
    assert "yourself" in await home.refuse("add_item", kind="away", title="Trip", people=["Rahul"], date=day(1))
    assert "weren't valid" in await home.refuse("add_item", kind="chore", title="Mop", repeat="hourly")
    assert (await home.asha.call("GET", f"{home.base}/requests"))["requests"] == []


async def test_several_at_once_and_mixed_with_a_question(home):
    await home.chore("Dishes", home.asha)
    done = {"functionCall": {"name": "move_chore", "args": {"chore": "dishes", "to": "done"}}}
    milk = {"functionCall": {"name": "add_item", "args": {"kind": "favor", "title": "Milk"}}}
    both = await home.chat.ask(reply(done, milk, done))
    assert [p["type"] for p in both["proposals"]] == ["turn", "draft"]
    assert (both["text"], len(home.chat.sent)) == ("", 1)
    people = {"functionCall": {"name": "list_people", "args": {}}}
    mixed = await home.chat.ask(reply(done, people), says("Everyone is home."))
    assert (mixed["text"], len(mixed["proposals"])) == ("Everyone is home.", 1)


async def test_the_approval_is_checked_again(home):
    """Someone else can finish it while the card is waiting."""
    await home.chore("Dishes", home.asha)
    give = await home.propose("give_chore", chore="dishes", person="Rahul")
    await home.approve(await home.propose("move_chore", chore="dishes", to="done"), who=home.rahul)
    assert "already" in (await home.approve(give, expect=409))["detail"]


# --- Voice -------------------------------------------------------------------


def heard(text):
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": json.dumps({"text": text})}]}}]})


async def record(who, flat_id, *replies, expect=200, body=b"sound", type="audio/webm;codecs=opus"):
    with respx.mock:
        route = respx.post(URL).mock(side_effect=list(replies))
        who.headers = {**who.headers, "Content-Type": type}
        result = await who.call("POST", f"/workspaces/{flat_id}/transcribe", expect, content=body)
        return result, [json.loads(c.request.content) for c in route.calls]


async def test_a_recording_becomes_text(flat):
    flat_id, asha, _ = flat
    result, [sent] = await record(asha, flat_id, heard("  kal 5 baje \n doodh lana "))
    assert result == {"text": "kal 5 baje doodh lana"}
    [part] = sent["contents"][0]["parts"]
    assert part["inlineData"] == {"mimeType": "audio/webm", "data": "c291bmQ="}
    async with get_sessionmaker()() as db:
        [call] = list(await db.scalars(select(AiCall)))
    assert (call.feature, call.status.value) == ("voice", "ok")
    assert "doodh" not in str(vars(call))


async def test_recordings_are_checked(flat, person):
    flat_id, asha, _ = flat
    await record(asha, flat_id, type="video/mp4", expect=415)
    await record(asha, flat_id, body=b"", expect=422)
    await record(asha, flat_id, body=b"x" * 2_000_001, expect=413)
    await record(await person("Stranger"), flat_id, expect=404)


async def test_silence_and_long_talks(flat):
    flat_id, asha, _ = flat
    assert (await record(asha, flat_id, heard(" ")))[0] == {"text": ""}
    assert len((await record(asha, flat_id, heard("x" * 900)))[0]["text"]) == 300


async def test_an_overloaded_model_is_asked_once_more(flat, monkeypatch):
    async def no_wait(_):
        pass

    monkeypatch.setattr("app.modules.ai.provider.asyncio.sleep", no_wait)
    flat_id, asha, _ = flat
    result, sent = await record(asha, flat_id, httpx.Response(503), heard("hi"))
    assert (result["text"], len(sent)) == ("hi", 2)
    result, _ = await record(asha, flat_id, httpx.Response(503), httpx.Response(503), expect=503)
    assert "busy" in result["detail"]
