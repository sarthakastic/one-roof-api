import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.modules.requests import service
from tests.conftest import join


def day(offset=0):
    return (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=offset)).isoformat()


class Requests:
    def __init__(self, flat_id):
        self.flat, self.base = f"/workspaces/{flat_id}", f"/workspaces/{flat_id}/requests"

    async def ask(self, who, *, to=None, expect=201, **over):
        body = {"title": "Buy milk", "asked_id": to and to.id, **over}
        return await who.call("POST", self.base, expect, json=body)

    async def do(self, who, action, request, expect=200):
        return await who.call(
            "PATCH", f"{self.base}/{request['id']}", expect, json={"action": action}
        )

    async def list(self, who, expect=200):
        return await who.call("GET", self.base, expect)

    async def history(self, who):
        return (await who.call("GET", f"{self.flat}/history"))["items"]

    async def leave(self, who, member):
        await who.call("DELETE", f"{self.flat}/members/{member.id}", 204)


@pytest.fixture
def requests(flat):
    return Requests(flat[0])


@pytest.fixture
async def priya(flat, person):
    priya = await person("Priya")
    await join(flat[0], priya)
    return priya


async def news(who):
    """The person's notifications, newest first."""
    items = (await who.call("GET", "/notifications"))["items"]
    return [(n["action"], n["data"]["actor_name"]) for n in items]


async def test_ask_everyone_accept_and_finish(flat, requests, priya):
    _, asha, rahul = flat
    made = await requests.ask(asha, title="  Buy   milk ", notes=" 2 litres ", needed_by=day())
    assert (made["title"], made["notes"], made["status"]) == ("Buy milk", "2 litres", "open")
    assert made["requester"]["name"] == "Asha"
    assert await news(rahul) == await news(priya) == [("request.created", "Asha")]
    assert await news(asha) == []

    taken = await requests.do(rahul, "accept", made)
    assert (taken["status"], taken["helper"]["name"]) == ("accepted", "Rahul")
    done = await requests.do(rahul, "done", made)
    assert done["status"] == "done" and done["closed_at"]
    assert await news(asha) == [("request.done", "Rahul"), ("request.accepted", "Rahul")]

    history = await requests.history(asha)
    assert [h["action"] for h in history[:3]] == [
        "request.done",
        "request.accepted",
        "request.created",
    ]
    assert history[0]["data"]["title"] == "Buy milk"
    assert "2 litres" not in str(history)


async def test_asking_one_person_tells_only_them(flat, requests, priya):
    _, asha, rahul = flat
    made = await requests.ask(asha, to=rahul)
    assert made["asked"]["name"] == "Rahul"
    assert await news(rahul) == [("request.asked_you", "Asha")]
    assert await news(priya) == []

    # Only the person asked can say no. Then it's open to everyone.
    await requests.do(priya, "decline", made, 409)
    declined = await requests.do(rahul, "decline", made)
    assert (declined["status"], declined["asked"]) == ("open", None)
    assert await news(asha) == [("request.declined", "Rahul")]
    assert await news(priya) == [("request.needs_someone", "Rahul")]
    await requests.do(rahul, "decline", made, 409)
    assert (await requests.do(priya, "accept", made))["helper"]["name"] == "Priya"


async def test_someone_else_can_help_before_the_person_asked(flat, requests, priya):
    _, asha, rahul = flat
    made = await requests.ask(asha, to=rahul)
    await requests.do(priya, "accept", made)
    await requests.do(rahul, "decline", made, 409)


async def test_helper_can_hand_it_back(flat, requests, priya):
    _, asha, rahul = flat
    made = await requests.ask(asha, to=rahul)
    await requests.do(rahul, "accept", made)
    await requests.do(priya, "release", made, 409)
    back = await requests.do(rahul, "release", made)
    assert (back["status"], back["helper"], back["asked"]) == ("open", None, None)
    assert (await news(asha))[0] == ("request.released", "Rahul")
    assert await news(priya) == [("request.needs_someone", "Rahul")]


async def test_two_people_accept_at_once(flat, requests, priya):
    _, asha, rahul = flat
    made = await requests.ask(asha)
    path, body = f"{requests.base}/{made['id']}", {"action": "accept"}
    replies = await asyncio.gather(
        *(p.client.patch(path, headers=p.headers, json=body) for p in (rahul, priya))
    )
    assert sorted(r.status_code for r in replies) == [200, 409]
    lost = next(r for r in replies if r.status_code == 409)
    assert "is already helping with this" in lost.json()["detail"]
    assert len(await news(asha)) == 1


async def test_repeating_a_change_does_nothing(flat, requests):
    _, asha, rahul = flat
    made = await requests.ask(asha)
    for action in ("accept", "accept", "done", "done"):
        await requests.do(rahul, action, made)
    assert len(await news(asha)) == 2


async def test_who_can_do_what(flat, requests, priya, person):
    _, asha, rahul = flat
    made = await requests.ask(asha)
    await requests.do(asha, "accept", made, 409)
    await requests.do(asha, "done", made, 409)
    await requests.do(rahul, "cancel", made, 403)
    await requests.do(rahul, "accept", made)
    await requests.do(priya, "done", made, 403)

    # The person who asked can confirm it too.
    await requests.do(asha, "done", made)
    assert (await news(rahul))[0] == ("request.confirmed", "Asha")
    await requests.do(rahul, "accept", made, 409)
    await requests.do(asha, "cancel", made, 409)

    stranger = await person("Stranger")
    await requests.list(stranger, 404)
    await requests.do(stranger, "accept", made, 404)
    other = await stranger.call(
        "POST",
        "/workspaces",
        201,
        json={"name": "B", "property_type": "pg", "city": "Pune", "resident_count": 1},
    )
    await Requests(other["id"]).do(stranger, "reopen", made, 404)


async def test_cancel_and_undo(flat, requests):
    _, asha, rahul = flat
    made = await requests.ask(asha)
    await requests.do(rahul, "accept", made)
    await requests.do(asha, "cancel", made)
    assert (await news(rahul))[0] == ("request.cancelled", "Asha")
    await requests.do(rahul, "accept", made, 409)
    await requests.do(rahul, "reopen", made, 403)
    back = await requests.do(asha, "reopen", made)
    assert (back["status"], back["helper"]["name"], back["closed_at"]) == (
        "accepted",
        "Rahul",
        None,
    )


async def test_invalid_requests(flat, requests, person):
    _, asha, _ = flat
    await requests.ask(asha, title="  ", expect=422)
    await requests.ask(asha, needed_by=day(-1), expect=422)
    await requests.ask(asha, needed_by=day(400), expect=422)
    await requests.ask(asha, needed_time="17:00", expect=422)
    await requests.ask(asha, to=asha, expect=422)
    await requests.ask(asha, to=await person("Stranger"), expect=409)


async def test_soonest_first_and_old_ones_drop_off(flat, requests, monkeypatch):
    _, asha, rahul = flat
    for title, needed_by in (("whenever", None), ("later", day(3)), ("today", day())):
        last = await requests.ask(asha, title=title, needed_by=needed_by)
    listed = await requests.list(rahul)
    assert listed["today"] == day()
    assert [r["title"] for r in listed["requests"]] == ["today", "later", "whenever"]

    await requests.do(asha, "cancel", last)
    assert len((await requests.list(asha))["requests"]) == 3
    later = datetime.now(timezone.utc) + timedelta(days=15)
    monkeypatch.setattr(service, "_now", lambda: later)
    assert [r["title"] for r in (await requests.list(asha))["requests"]] == ["later", "whenever"]


async def test_leaving_closes_and_frees_requests(flat, requests, priya):
    _, asha, rahul = flat
    helping = await requests.ask(asha, title="helping")
    asked = await requests.ask(asha, title="asked", to=rahul)
    covered = await requests.ask(asha, title="covered", to=rahul)
    own = await requests.ask(rahul, title="own")
    await requests.do(rahul, "accept", helping)
    await requests.do(priya, "accept", covered)
    await requests.do(priya, "accept", own)
    await requests.leave(rahul, rahul)

    now = {r["title"]: r for r in (await requests.list(asha))["requests"]}
    assert {t: r["status"] for t, r in now.items()} == {
        "helping": "open",
        "asked": "open",
        "covered": "accepted",
        "own": "cancelled",
    }
    assert now["helping"]["helper"] is now["asked"]["asked"] is None
    assert now["covered"]["helper"]["name"] == "Priya"

    assert (await news(priya))[0] == ("request.closed_on_leaving", "Rahul")
    assert (await news(asha))[:2] == [("request.reopened_on_leaving", "Rahul")] * 2
    entry = next(h for h in await requests.history(asha) if h["action"] == "request.closed_out")
    assert entry["data"]["cancelled"] == ["own"]
    assert entry["data"]["reopened"] == ["helping", "asked"]
    # The helper can't bring back a request from someone who has moved out.
    await requests.do(priya, "reopen", own, 403)
    await requests.list(rahul, 403)


async def test_undo_after_the_helper_left(flat, requests):
    _, asha, rahul = flat
    made = await requests.ask(asha, to=rahul)
    await requests.do(rahul, "accept", made)
    await requests.do(rahul, "done", made)
    await requests.leave(asha, rahul)
    back = await requests.do(asha, "reopen", made)
    assert (back["status"], back["helper"], back["asked"]) == ("open", None, None)


async def test_optional_time(flat, requests):
    _, asha, _ = flat
    for title, needed_time in (("any time", None), ("evening", "17:30:45"), ("morning", "09:00")):
        await requests.ask(asha, title=title, needed_by=day(1), needed_time=needed_time)
    listed = (await requests.list(asha))["requests"]
    assert [(r["title"], r["needed_time"]) for r in listed] == [
        ("morning", "09:00:00"),
        ("evening", "17:30:00"),
        ("any time", None),
    ]
