from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.modules.availability import service as availability_service
from app.modules.chores import service as chores_service
from tests.conftest import join

INDIA = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = datetime.now(timezone.utc)

        def day(self, offset=0):
            return (self.now.astimezone(INDIA).date() + timedelta(days=offset)).isoformat()

    clock = Clock()
    for module in (availability_service, chores_service):
        monkeypatch.setattr(module, "_now", lambda: clock.now)
    return clock


@pytest.fixture
async def priya(flat, person):
    priya = await person("Priya")
    await join(flat[0], priya)
    return priya


class Home:
    def __init__(self, flat_id, clock):
        self.base, self.clock = f"/workspaces/{flat_id}", clock

    async def chore(self, who, *people, **over):
        body = {"title": "Dishes", "repeat": "daily", "start_date": self.clock.day()}
        body |= {"people": [p.id for p in people], **over}
        return await who.call("POST", f"{self.base}/chores", 201, json=body)

    async def turns(self, who):
        """Open turns by day from now."""
        board = await who.call("GET", f"{self.base}/chores")
        days = {self.clock.day(i): i for i in range(-40, 60)}
        return {days[t["due_date"]]: t for t in board["turns"] if t["status"] == "pending"}

    async def summary(self, who, *days):
        turns = await self.turns(who)
        name = lambda p: p and p["name"]  # noqa: E731
        return [
            (name(turns[d]["assignee"]), name(turns[d]["covering_for"]), name(turns[d]["suggested"]))
            for d in days
        ]

    async def go(self, who, first, last, expect=201, **over):
        body = {"starts_on": self.clock.day(first), "ends_on": self.clock.day(last), **over}
        return await who.call("POST", f"{self.base}/availability/away", expect, json=body)

    async def back(self, who, expect=200):
        [me] = [p for p in (await self.see(who))["people"] if p["user_id"] == who.id]
        path = f"{self.base}/availability/away/{me['away'][0]['id']}"
        return await who.call("DELETE", path, expect)

    async def see(self, who, expect=200):
        return await who.call("GET", f"{self.base}/availability", expect)

    async def answer(self, who, turns, accept, expect=204):
        body = {"turn_ids": [t["id"] for t in turns], "accept": accept}
        await who.call("POST", f"{self.base}/chore-cover", expect, json=body)

    async def history(self, who):
        return (await who.call("GET", f"{self.base}/history"))["items"]


@pytest.fixture
def home(flat, clock):
    return Home(flat[0], clock)


async def news(who):
    items = (await who.call("GET", "/notifications"))["items"]
    return [(n["action"], n["data"]) for n in items]


async def test_turns_are_freed_and_the_rotation_goes_on(flat, home, priya):
    _, asha, rahul = flat
    await home.chore(asha, asha, rahul)
    await home.go(asha, 2, 4)
    # Only Asha's own turns, only while she's away. Rahul shares the chore, so he's asked first.
    assert await home.summary(asha, 0, 1, 2, 3, 4, 5, 6) == [
        ("Asha", None, None),
        ("Rahul", None, None),
        (None, "Asha", "Rahul"),
        ("Rahul", None, None),
        (None, "Asha", "Rahul"),
        ("Rahul", None, None),
        ("Asha", None, None),
    ]
    [(action, data)] = await news(rahul)
    assert (action, data["actor_name"], data["titles"], data["count"]) == (
        "chore.cover_asked",
        "Asha",
        ["Dishes"],
        2,
    )
    assert await news(priya) == []


async def test_accepting_and_declining(flat, home, priya):
    _, asha, rahul = flat
    await home.chore(asha, asha)
    await home.go(asha, 0, 1)
    turns = await home.turns(asha)
    # Nobody shares it, so it's spread out.
    first, second = turns[0], turns[1]
    assert {first["suggested"]["name"], second["suggested"]["name"]} == {"Rahul", "Priya"}
    ask = {"Rahul": rahul, "Priya": priya}
    one, other = ask[first["suggested"]["name"]], ask[second["suggested"]["name"]]

    await home.answer(one, [first], True)
    # Saying no only works if you were asked, and passes it on.
    await home.answer(one, [second], False, 409)
    await home.answer(other, [second], False)
    turn = (await home.turns(asha))[1]
    assert turn["suggested"]["user_id"] == one.id
    await home.answer(one, [turn], False)
    assert (await home.summary(asha, 1)) == [(None, "Asha", None)]
    # Taken already.
    await home.answer(other, [first], True, 409)

    action, data = (await news(asha))[0]
    assert (action, data["title"], data["count"]) == ("chore.covered", "Dishes", 1)
    actions = [h["action"] for h in await home.history(asha)]
    assert actions[:4] == [
        "chore.cover_declined",
        "chore.cover_declined",
        "chore.covered",
        "away.added",
    ]


async def test_admins_hear_when_nobody_can_cover(flat, home):
    _, asha, rahul = flat
    await home.chore(rahul, rahul)
    await home.go(rahul, 0, 0)
    turn = (await home.turns(asha))[0]
    assert turn["suggested"]["name"] == "Asha"
    await home.answer(asha, [turn], False)
    assert (await news(asha))[0][0] == "chore.nobody_to_cover"
    # An admin can still give it to someone, and the away person hears about it.
    path = f"{home.base}/chore-turns/{turn['id']}"
    given = await asha.call("PATCH", path, json={"assignee_id": asha.id})
    assert (given["assignee"]["name"], given["covering_for"]["name"]) == ("Asha", "Rahul")
    assert (await news(rahul))[0][0] == "chore.covered"


async def test_coming_back_early(flat, home, clock):
    _, asha, rahul = flat
    await home.chore(asha, asha)
    await home.go(asha, 0, 5)
    turns = await home.turns(asha)
    await home.answer(rahul, [turns[3]], True)

    clock.now += timedelta(days=2)
    seen = await home.back(asha)
    assert seen["people"][0]["away"] == []
    # The days she was gone stay open to anyone, and Rahul keeps what he agreed to.
    assert await home.summary(asha, -2, -1, 0, 1, 2, 3) == [
        (None, "Asha", "Rahul"),
        (None, "Asha", "Rahul"),
        ("Asha", None, None),
        ("Rahul", "Asha", None),
        ("Asha", None, None),
        ("Asha", None, None),
    ]
    latest = (await home.history(asha))[0]
    assert (latest["action"], latest["data"]["starts_on"]) == ("away.ended_early", clock.day(-2))


async def test_cancelling_a_trip(flat, home):
    _, asha, rahul = flat
    await home.chore(asha, asha)
    await home.go(asha, 3, 5)
    await home.back(asha)
    assert await home.summary(asha, 3, 5) == [("Asha", None, None)] * 2
    assert (await home.history(asha))[0]["action"] == "away.cancelled"
    await home.go(asha, 3, 5)


async def test_turns_made_later_are_covered_too(flat, home, clock):
    _, asha, rahul = flat
    await home.go(asha, 0, 40)
    await home.chore(asha, asha, rahul)
    assert await home.summary(asha, 0, 1) == [(None, "Asha", "Rahul"), ("Rahul", None, None)]
    clock.now += timedelta(days=5)
    assert (await home.summary(asha, 29))[0] == (None, "Asha", "Rahul")
    assert (await home.summary(asha, 35 - 5))[0] == ("Rahul", None, None)

    # A one-time chore for someone who's away asks for cover instead of saying "it's yours".
    before = len(await news(asha))
    await home.chore(rahul, asha, title="Bins", repeat="once", start_date=clock.day(1))
    assert len(await news(asha)) == before


async def test_two_people_away_and_keeping_chores(flat, home, priya):
    _, asha, rahul = flat
    await home.chore(asha, asha, rahul)
    await home.go(rahul, 0, 3, cover_chores=False)
    assert await home.summary(asha, 1) == [("Rahul", None, None)]
    await home.go(asha, 0, 1)
    # Rahul is away as well, so Priya is asked.
    assert await home.summary(asha, 0) == [(None, "Asha", "Priya")]


async def test_started_and_archived_chores_are_left_alone(flat, home):
    _, asha, rahul = flat
    await home.chore(asha, asha)
    gone = await home.chore(asha, asha, title="Old")
    await asha.call("DELETE", f"{home.base}/chores/{gone['id']}", 204)
    turn = (await home.turns(asha))[0]
    await asha.call("PATCH", f"{home.base}/chore-turns/{turn['id']}", json={"status": "doing"})
    await home.go(asha, 0, 1)
    board = await asha.call("GET", f"{home.base}/chores")
    assert board["turns"][0]["assignee"]["name"] == "Asha"
    [(_, data)] = await news(rahul)
    assert (data["titles"], data["count"]) == (["Dishes"], 1)


async def test_leaving_while_away_or_asked(flat, home, priya):
    flat_id, asha, rahul = flat
    await home.chore(asha, rahul, asha)
    await home.go(rahul, 0, 0)
    assert await home.summary(asha, 0) == [(None, "Rahul", "Asha")]
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    assert await home.summary(asha, 0) == [("Asha", None, None)]
    await join(flat_id, rahul)
    assert all(p["away"] == [] for p in (await home.see(asha))["people"])

    # If the person asked moves out, someone else is asked.
    await home.go(asha, 1, 1)
    [(_, _, asked)] = await home.summary(asha, 1)
    leaver, other = (rahul, "Priya") if asked == "Rahul" else (priya, "Rahul")
    await leaver.call("DELETE", f"/workspaces/{flat_id}/members/{leaver.id}", 204)
    assert await home.summary(asha, 1) == [(None, "Asha", other)]


async def test_away_dates_are_checked(flat, home, person):
    _, asha, rahul = flat
    await home.go(asha, -1, 2, 422)
    await home.go(asha, 3, 2, 422)
    await home.go(asha, 0, 400, 422)
    await home.go(asha, 2, 4)
    await home.go(asha, 4, 6, 409)
    await home.go(asha, 5, 6)
    await home.go(rahul, 2, 4)
    # Only your own trips.
    [mine] = [p for p in (await home.see(rahul))["people"] if p["user_id"] == asha.id]
    path = f"{home.base}/availability/away/{mine['away'][0]['id']}"
    await rahul.call("DELETE", path, 404)
    await home.see(await person("Stranger"), 404)


async def test_status_with_an_end_time(flat, home, clock):
    _, asha, rahul = flat
    path = f"{home.base}/availability/me"
    until = (clock.now + timedelta(hours=2)).isoformat()
    body = {"status": "busy", "message": "  Interview  at 8 ", "until": until}
    await asha.call("PUT", path, json=body)
    [seen, other] = (await home.see(rahul))["people"]
    assert (seen["status"], seen["message"]) == ("busy", "Interview at 8")
    assert other["status"] is None

    clock.now += timedelta(hours=3)
    assert (await home.see(rahul))["people"][0]["status"] is None
    await asha.call("PUT", path, 422, json=body)
    await asha.call("PUT", path, 422, json={"status": "dnd", "until": "2026-12-27T10:00:00"})
    await asha.call("PUT", path, json={"status": "dnd"})
    cleared = await asha.call("PUT", path, json={"status": None, "message": "hello"})
    assert (cleared["people"][0]["status"], cleared["people"][0]["message"]) == (None, None)
    # Personal, so not in the permanent history.
    assert "Interview" not in str(await home.history(asha))


async def test_general_favors_skip_people_who_are_away(flat, home, priya):
    _, asha, rahul = flat
    await home.go(rahul, 0, 1)
    for body in ({"title": "Milk"}, {"title": "Key", "asked_id": rahul.id}):
        await asha.call("POST", f"{home.base}/requests", 201, json=body)
    assert [d["title"] for _, d in await news(rahul)] == ["Key"]
    assert [d["title"] for _, d in await news(priya)] == ["Milk"]
