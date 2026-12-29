import uuid
from datetime import date, datetime, time, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select

from app.core.db import get_sessionmaker
from app.modules.activity.models import ActivityLog
from app.modules.ai import service as ai
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace
from tests.conftest import FLAT, Person, make_token


@pytest.fixture
def guest(client):
    def make() -> Person:
        p = Person(client, uuid.uuid4(), "")
        p.headers = {"Authorization": f"Bearer {make_token(p.id, '', guest=True)}"}
        return p

    return make


async def open_flat(who) -> str:
    return (await who.call("POST", "/demo"))["workspace_id"]


async def test_visitor_gets_a_lived_in_flat(guest):
    visitor = guest()
    flat = await open_flat(visitor)
    me = await visitor.call("GET", "/me")
    assert (me["name"], me["is_demo"], me["needs_profile"], me["email"]) == ("Asha", True, False, None)

    members = await visitor.call("GET", f"/workspaces/{flat}/members")
    assert [m["name"] for m in members] == ["Asha", "Rahul", "Priya", "Kabir"]
    assert members[0]["role"] == "admin"

    board = await visitor.call("GET", f"/workspaces/{flat}/chores")
    titles = {c["id"]: c["title"] for c in board["chores"]}
    today = [t for t in board["turns"] if t["due_date"] == board["today"]]
    assert {(titles[t["chore_id"]], t["assignee"]["name"]) for t in today} == {
        ("Wash the dishes", "Asha"),
        ("Take out the trash", "Priya"),
    }
    overdue = [t for t in board["turns"] if t["due_date"] < board["today"] and not t["closed_at"]]
    assert [titles[t["chore_id"]] for t in overdue] == ["Pay the wifi bill"]
    # Kabir is away, so someone at home has been asked.
    waiting = [t for t in board["turns"] if t["covering_for"] and not t["closed_at"]]
    assert waiting and all(t["covering_for"]["name"] == "Kabir" and t["suggested"] for t in waiting)

    favors = await visitor.call("GET", f"/workspaces/{flat}/requests")
    assert "Let the plumber in" in str(favors)
    news = await visitor.call("GET", "/notifications")
    assert "request.asked_you" in [n["action"] for n in news["items"]]


async def test_history_runs_in_order(guest):
    visitor = guest()
    flat = await open_flat(visitor)
    items = (await visitor.call("GET", f"/workspaces/{flat}/history?limit=100"))["items"]
    times = [datetime.fromisoformat(i["created_at"]) for i in items]
    assert times == sorted(times, reverse=True)
    assert times[0] <= datetime.now(timezone.utc)
    assert items[-1]["action"] == "workspace.created"


async def test_opening_it_again_keeps_the_same_flat(guest):
    visitor = guest()
    assert await open_flat(visitor) == await open_flat(visitor)


async def test_visitors_cant_see_each_other(guest):
    one, two = guest(), guest()
    first, second = await open_flat(one), await open_flat(two)
    assert first != second
    await one.call("GET", f"/workspaces/{second}", 404)
    await one.call("POST", f"/workspaces/{second}/requests", 404, json={"title": "Hi"})
    async with get_sessionmaker()() as db:
        # Two visitors and one set of flatmates.
        assert await db.scalar(select(func.count()).select_from(User)) == 5


async def test_visitor_can_use_the_flat(guest):
    visitor = guest()
    flat = await open_flat(visitor)
    board = await visitor.call("GET", f"/workspaces/{flat}/chores")
    turn = next(t for t in board["turns"] if t["assignee"] and t["assignee"]["name"] == "Asha")
    path = f"/workspaces/{flat}/chore-turns/{turn['id']}"
    assert (await visitor.call("PATCH", path, json={"status": "done"}))["closed_by"]["name"] == "Asha"


async def test_demo_stays_inside_its_flat(guest, flat):
    real_flat, asha, _ = flat
    code = (await asha.call("POST", f"/workspaces/{real_flat}/invite"))["code"]
    visitor = guest()
    mine = await open_flat(visitor)
    await visitor.call("POST", "/workspaces", 403, json=FLAT)
    await visitor.call("POST", f"/workspaces/{mine}/invite", 403)
    await visitor.call("POST", f"/invites/{code}/join", 403)
    await visitor.call("DELETE", f"/workspaces/{mine}/members/{visitor.id}", 403)
    await visitor.call("DELETE", "/me", 403)
    await visitor.call("POST", "/me/telegram/link", 403)
    assert (await visitor.call("GET", "/me/telegram"))["available"] is False


async def test_people_who_are_logged_in_dont_get_one(person):
    await (await person("Asha")).call("POST", "/demo", 403)


async def test_token_must_really_be_a_guest(client):
    headers = {"Authorization": f"Bearer {make_token(phone='')}"}
    assert (await client.post("/demo", headers=headers)).status_code == 401


async def test_daily_limits(guest, person):
    visitors = [guest() for _ in range(4)]
    flats = [await open_flat(v) for v in visitors[:3]]
    await visitors[3].call("POST", "/demo", 429)
    # People who already have one, and real flats, aren't affected.
    assert await open_flat(visitors[0]) == flats[0]
    await (await person("Meera")).call("POST", "/workspaces", 201, json=FLAT)


async def test_visitor_change_limit(guest):
    visitor = guest()
    path = f"/workspaces/{await open_flat(visitor)}/requests"
    async with get_sessionmaker()() as db:
        used = await db.scalar(
            select(func.count()).where(
                ActivityLog.actor_id == uuid.UUID(visitor.id),
                ActivityLog.created_at > datetime.now(timezone.utc) - timedelta(days=1),
            )
        )
    for _ in range(20 - used):
        await visitor.call("POST", path, 201, json={"title": "Buy eggs"})
    await visitor.call("POST", path, 429, json={"title": "Buy eggs"})


async def test_ai_limits(guest, person):
    async def ask(who, flat):
        async with get_sessionmaker()() as db:
            user = await db.get_one(User, uuid.UUID(who.id))
            await ai._start_call(db, uuid.UUID(flat), user, "assistant", "The assistant", 3)

    one, two = guest(), guest()
    first, second = await open_flat(one), await open_flat(two)
    await ask(one, first)
    await ask(one, first)
    with pytest.raises(ai.HTTPException, match="limit of 2 AI credits a day.*log in to get more"):
        await ask(one, first)
    await ask(two, second)
    with pytest.raises(ai.HTTPException, match="The demo is out of AI credits.*log in"):
        await ask(two, second)
    # Real people keep their own allowance.
    meera = await person("Meera")
    await ask(meera, (await meera.call("POST", "/workspaces", 201, json=FLAT))["id"])


@pytest.mark.parametrize("hour", [0, 9, 23])
async def test_works_at_any_hour(guest, monkeypatch, hour):
    """Just after midnight in India, "three hours ago" was yesterday."""
    from zoneinfo import ZoneInfo

    from app.modules.demo import service

    moment = datetime.combine(date.today(), time(hour, 5), ZoneInfo("Asia/Kolkata"))
    monkeypatch.setattr(service, "datetime", SimpleNamespace(now=lambda tz: moment.astimezone(tz)))
    visitor = guest()
    flat = await open_flat(visitor)
    items = (await visitor.call("GET", f"/workspaces/{flat}/history?limit=100"))["items"]
    times = [datetime.fromisoformat(i["created_at"]) for i in items]
    assert times == sorted(times, reverse=True)
    async with get_sessionmaker()() as db:
        assert (await db.get_one(Workspace, uuid.UUID(flat))).name == "Sunrise 402"
