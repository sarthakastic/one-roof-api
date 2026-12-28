import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.modules.chores import service
from tests.conftest import join

INDIA = ZoneInfo("Asia/Kolkata")


@pytest.fixture
def clock(monkeypatch):
    """Moves "now" for chores, in whole days."""

    class Clock:
        now = datetime.now(timezone.utc)

        def skip(self, days):
            self.now += timedelta(days=days)

        def day(self, offset=0):
            return (self.now.astimezone(INDIA).date() + timedelta(days=offset)).isoformat()

    clock = Clock()
    monkeypatch.setattr(service, "_now", lambda: clock.now)
    return clock


class Chores:
    def __init__(self, flat_id, clock):
        self.base, self.clock = f"/workspaces/{flat_id}", clock

    def body(self, *people, **over):
        return {
            "title": "Dishes",
            "repeat": "daily",
            "start_date": self.clock.day(),
            "people": [p.id for p in people],
            **over,
        }

    async def add(self, who, *people, expect=201, **over):
        return await who.call(
            "POST", f"{self.base}/chores", expect, json=self.body(*people, **over)
        )

    async def edit(self, who, chore, *people, expect=200, **over):
        return await who.call(
            "PUT", f"{self.base}/chores/{chore['id']}", expect, json=self.body(*people, **over)
        )

    async def board(self, who, expect=200):
        return await who.call("GET", f"{self.base}/chores", expect)

    async def turns(self, who, status="pending"):
        return [t for t in (await self.board(who))["turns"] if t["status"] == status]

    async def names(self, who, count):
        return [t["assignee"] and t["assignee"]["name"] for t in (await self.turns(who))[:count]]

    async def change(self, who, turn, expect=200, **data):
        return await who.call("PATCH", f"{self.base}/chore-turns/{turn['id']}", expect, json=data)

    async def history(self, who):
        return (await who.call("GET", f"{self.base}/history"))["items"]


@pytest.fixture
def chores(flat, clock):
    return Chores(flat[0], clock)


async def test_rotation_takes_turns_for_the_next_30_days(flat, chores, clock):
    _, asha, rahul = flat
    created = await chores.add(rahul, rahul, asha)
    assert [p["name"] for p in created["people"]] == ["Rahul", "Asha"]

    board = await chores.board(asha)
    assert board["today"] == clock.day()
    assert len(board["turns"]) == 31
    assert board["turns"][0]["due_date"] == clock.day()
    assert await chores.names(asha, 4) == ["Rahul", "Asha", "Rahul", "Asha"]


async def test_missed_turn_stays_with_the_person_and_rotation_moves_on(flat, chores, clock):
    _, asha, rahul = flat
    await chores.add(asha, asha, rahul)
    clock.skip(2)
    turns = await chores.turns(asha)
    assert [t["due_date"] for t in turns[:3]] == [clock.day(-2), clock.day(-1), clock.day()]
    assert await chores.names(asha, 3) == ["Asha", "Rahul", "Asha"]
    # Topped up, still alternating all the way.
    assert turns[-1]["due_date"] == clock.day(30)
    names = await chores.names(asha, 33)
    assert names == ["Asha", "Rahul"] * 16 + ["Asha"]


async def test_long_gap_does_not_flood_the_flat(flat, chores, clock):
    _, asha, _ = flat
    await chores.add(asha, asha)
    clock.skip(100)
    dates = [t["due_date"] for t in await chores.turns(asha)]
    assert clock.day(-50) not in dates
    assert dates[-31] == clock.day()


async def test_rare_chores_always_have_an_upcoming_turn(flat, chores, clock):
    _, asha, rahul = flat
    start = clock.day(3)
    await chores.add(asha, asha, rahul, repeat="monthly", interval=6, start_date=start)
    [turn] = await chores.turns(asha)
    assert turn["due_date"] == start
    await chores.change(asha, turn, status="done")
    [upcoming] = await chores.turns(asha)
    assert upcoming["due_date"] > clock.day(150)
    assert upcoming["assignee"]["name"] == "Rahul"


async def test_done_undo_and_skip(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha, asha, title="Bins")
    turn = (await chores.turns(asha))[0]

    done = await chores.change(rahul, turn, status="done")
    assert (done["status"], done["closed_by"]["name"]) == ("done", "Rahul")
    # A second tap keeps the first person's credit.
    again = await chores.change(asha, turn, status="done")
    assert again["closed_by"]["name"] == "Rahul"
    await chores.change(asha, turn, 409, status="skipped")
    assert len(await chores.turns(asha, "done")) == 1

    undone = await chores.change(asha, turn, status="pending")
    assert undone["status"] == "pending" and undone["closed_by"] is None
    await chores.change(asha, turn, status="skipped")

    items = await chores.history(asha)
    assert [i["action"] for i in items[:4]] == [
        "chore.skipped",
        "chore.reopened",
        "chore.done",
        "chore.created",
    ]
    assert items[2]["data"]["member_name"] == "Asha" and items[2]["data"]["title"] == "Bins"


async def test_finished_turns_leave_the_board_the_next_day(flat, chores, clock):
    _, asha, _ = flat
    await chores.add(asha, asha)
    await chores.change(asha, (await chores.turns(asha))[0], status="done")
    clock.skip(1)
    assert await chores.turns(asha, "done") == []


async def test_covering_one_turn_keeps_the_rotation_order(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha, asha, rahul)
    turn = (await chores.turns(asha))[0]
    changed = await chores.change(asha, turn, assignee_id=rahul.id)
    assert changed["assignee"]["name"] == "Rahul"
    assert await chores.names(asha, 3) == ["Rahul", "Rahul", "Asha"]
    assert (await chores.change(asha, turn, assignee_id=None))["assignee"] is None


async def test_editing_keeps_past_turns_and_rebuilds_the_rest(flat, chores, clock):
    _, asha, rahul = flat
    chore = await chores.add(asha, asha, rahul)
    start = clock.day()
    first, second = (await chores.turns(asha))[:2]
    await chores.change(asha, first, status="done")
    clock.skip(2)

    await chores.edit(asha, chore, rahul, title="Wash up", interval=2, start_date=start)
    turns = await chores.turns(asha)
    # Yesterday's miss stays; the finished turn wasn't touched.
    assert [t["due_date"] for t in turns[:3]] == [clock.day(-1), clock.day(), clock.day(2)]
    assert turns[0]["id"] == second["id"]
    assert await chores.names(asha, 3) == ["Rahul", "Rahul", "Rahul"]
    data = (await chores.history(asha))[0]["data"]
    assert data["changes"] == ["title", "schedule", "people"] and data["old_title"] == "Dishes"


async def test_renaming_does_not_disturb_turns_or_covers(flat, chores):
    _, asha, rahul = flat
    chore = await chores.add(asha, asha, rahul)
    turn = (await chores.turns(asha))[0]
    await chores.change(asha, turn, assignee_id=rahul.id)
    before = await chores.turns(asha)
    await chores.edit(asha, chore, asha, rahul, title="Plates")
    assert await chores.turns(asha) == before
    # Saving without changes isn't history.
    count = len(await chores.history(asha))
    await chores.edit(asha, chore, asha, rahul, title="Plates")
    assert len(await chores.history(asha)) == count


async def test_editing_continues_the_rotation_where_it_was(flat, chores, clock):
    _, asha, rahul = flat
    start = clock.day()
    chore = await chores.add(asha, asha, rahul)
    clock.skip(1)
    await chores.edit(asha, chore, asha, rahul, interval=2, start_date=start)
    pending = [t for t in await chores.turns(asha) if t["due_date"] >= clock.day()]
    assert [t["assignee"]["name"] for t in pending[:2]] == ["Rahul", "Asha"]


async def test_one_off_chore_can_be_moved_when_overdue(flat, chores, clock):
    _, asha, rahul = flat
    start = clock.day()
    chore = await chores.add(asha, asha, repeat="once")
    clock.skip(3)
    # Changing only the person keeps the overdue turn.
    await chores.edit(asha, chore, rahul, repeat="once", start_date=start)
    [turn] = await chores.turns(asha)
    assert (turn["due_date"], turn["assignee"]["name"]) == (start, "Rahul")
    await chores.edit(asha, chore, rahul, repeat="once", start_date=clock.day(1))
    [turn] = await chores.turns(asha)
    assert turn["due_date"] == clock.day(1)


async def test_archiving_keeps_history(flat, chores):
    _, asha, rahul = flat
    chore = await chores.add(asha, asha)
    turn = (await chores.turns(asha))[0]
    path = f"{chores.base}/chores/{chore['id']}"
    await rahul.call("DELETE", path, 403)
    await asha.call("DELETE", path, 204)
    board = await chores.board(rahul)
    assert board["chores"] == board["turns"] == []
    await chores.change(asha, turn, 409, status="done")
    assert (await chores.history(rahul))[0]["action"] == "chore.archived"


async def test_who_can_edit(flat, chores):
    _, asha, rahul = flat
    by_admin = await chores.add(asha)
    by_member = await chores.add(rahul)
    await chores.edit(rahul, by_admin, expect=403)
    await chores.edit(rahul, by_member, title="Mine")
    await chores.edit(asha, by_member, title="Admin can too")
    flags = {c["id"]: c["can_edit"] for c in (await chores.board(rahul))["chores"]}
    assert flags == {by_admin["id"]: False, by_member["id"]: True}


async def test_outsiders_and_past_members_are_kept_out(flat, chores, person):
    flat_id, asha, rahul = flat
    chore = await chores.add(asha, asha)
    turn = (await chores.turns(asha))[0]
    zoya = await person("Zoya")
    other = Chores((await zoya.call("POST", "/workspaces", 201, json={
        "name": "Other", "property_type": "house", "city": "Pune", "resident_count": 1,
    }))["id"], chores.clock)
    await chores.board(zoya, 404)
    # Ids from another flat don't work through your own flat.
    await other.change(zoya, turn, 404, status="done")
    await other.edit(zoya, chore, expect=404)
    await chores.add(asha, zoya, expect=409)

    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await chores.board(rahul, 403)
    await chores.change(rahul, turn, 403, status="done")


@pytest.mark.parametrize(
    "over",
    [
        {"title": "  "},
        {"repeat": "weekly"},
        {"repeat": "weekly", "weekdays": [7]},
        {"interval": 0},
        {"start_date": "2020-01-01"},
        {"start_date": "2099-01-01"},
    ],
)
async def test_bad_input_is_rejected(flat, chores, over):
    await chores.add(flat[1], expect=422, **over)


async def test_one_off_takes_one_person(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha, asha, rahul, repeat="once", expect=422)
    await chores.add(asha, asha, asha, expect=422)


async def test_leaving_passes_turns_to_the_next_person(flat, chores, person):
    flat_id, asha, rahul = flat
    meera = await person("Meera")
    await join(flat_id, meera)
    await chores.add(asha, asha, rahul, meera, title="Dishes")
    await chores.add(asha, rahul, title="Bins", repeat="once")
    await chores.add(asha, asha, title="Plants", repeat="once")
    board = await chores.board(asha)
    plants_id = board["chores"][2]["id"]
    [turn] = [t for t in board["turns"] if t["chore_id"] == plants_id]
    await chores.change(rahul, turn, assignee_id=rahul.id)

    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)

    board = await chores.board(asha)
    dishes, bins, plants = (c["id"] for c in board["chores"])

    def names(chore_id):
        turns = [t for t in board["turns"] if t["chore_id"] == chore_id]
        return [t["assignee"] and t["assignee"]["name"] for t in turns]

    assert names(dishes)[:4] == ["Asha", "Meera", "Asha", "Meera"]
    assert names(bins) == [None]
    # A turn he was covering goes back to its owner.
    assert names(plants) == ["Asha"]
    handed = next(i for i in await chores.history(asha) if i["action"] == "chore.handed_over")
    assert handed["data"]["titles"] == ["Dishes", "Bins", "Plants"]
    assert "Rahul" not in str(board)


async def test_leaving_frees_overdue_turns_and_keeps_order_later(flat, chores, clock):
    flat_id, asha, rahul = flat
    clock.now -= timedelta(days=1)
    await chores.add(asha, rahul, asha)
    clock.skip(1)
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    assert await chores.names(asha, 3) == [None, "Asha", "Asha"]
    clock.skip(20)
    assert (await chores.turns(asha))[-1]["assignee"]["name"] == "Asha"


async def test_undo_after_the_person_left(flat, chores):
    flat_id, asha, rahul = flat
    await chores.add(asha, rahul, repeat="once")
    [turn] = await chores.turns(asha)
    await chores.change(rahul, turn, status="done")
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    assert (await chores.change(asha, turn, status="pending"))["assignee"] is None


async def test_opening_together_creates_each_turn_once(flat, chores, clock):
    _, asha, rahul = flat
    await chores.add(asha, asha, rahul)
    clock.skip(10)
    boards = await asyncio.gather(*(chores.board(p) for p in (asha, rahul) * 4))
    assert all(b["turns"] == boards[0]["turns"] for b in boards)
    dates = [t["due_date"] for t in boards[0]["turns"]]
    assert len(dates) == len(set(dates)) == 41


async def test_finishing_together_counts_once(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha, asha)
    turn = (await chores.turns(asha))[0]
    results = await asyncio.gather(*(chores.change(p, turn, status="done") for p in (asha, rahul)))
    assert results[0]["closed_by"] == results[1]["closed_by"]
    actions = [i["action"] for i in await chores.history(asha)]
    assert actions.count("chore.done") == 1


# --- Board stages ---


async def test_starting_takes_the_turn_on_without_changing_the_order(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha, asha, rahul)
    turn = (await chores.turns(asha))[0]
    started = await chores.change(rahul, turn, status="doing")
    assert (started["status"], started["assignee"]["name"]) == ("doing", "Rahul")
    assert await chores.names(asha, 2) == ["Rahul", "Asha"]
    r = await chores.change(asha, turn, 409, status="doing")
    assert r["detail"] == "Rahul is already on it"
    # Undo restores the stage and the person together.
    undone = await chores.change(rahul, turn, status="pending", assignee_id=asha.id)
    assert (undone["status"], undone["assignee"]["name"]) == ("pending", "Asha")
    actions = [i["action"] for i in await chores.history(asha)]
    assert actions[:2] == ["chore.put_back", "chore.started"]


async def test_pulling_an_upcoming_turn_forward_and_back(flat, chores):
    _, asha, _ = flat
    await chores.add(asha, asha)
    turn = (await chores.turns(asha))[3]
    assert (await chores.change(asha, turn, status="todo"))["status"] == "todo"
    assert (await chores.change(asha, turn, status="doing"))["status"] == "doing"
    assert (await chores.change(asha, turn, status="done"))["status"] == "done"
    assert (await chores.change(asha, turn, status="doing"))["closed_by"] is None
    assert (await chores.change(asha, turn, status="pending"))["status"] == "pending"


async def test_giving_away_a_started_turn_puts_it_back(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha, asha)
    turn = (await chores.turns(asha))[0]
    await chores.change(asha, turn, status="doing")
    given = await chores.change(asha, turn, assignee_id=rahul.id)
    assert (given["status"], given["assignee"]["name"]) == ("pending", "Rahul")


@pytest.mark.parametrize(
    "change", [{}, {"status": None}, {"status": "done", "assignee_id": None},
               {"status": "doing", "assignee_id": None}]
)
async def test_unclear_moves_are_rejected(flat, chores, change):
    _, asha, _ = flat
    await chores.add(asha, asha)
    await chores.change(asha, (await chores.turns(asha))[0], 422, **change)


async def test_editing_the_schedule_keeps_started_turns(flat, chores, clock):
    _, asha, rahul = flat
    chore = await chores.add(asha, asha, rahul)
    today, _, later = (await chores.turns(asha))[:3]
    await chores.change(asha, today, status="doing")
    await chores.change(asha, later, status="todo")
    await chores.edit(asha, chore, asha, rahul, interval=3)
    assert [t["id"] for t in await chores.turns(asha, "doing")] == [today["id"]]
    assert [t["id"] for t in await chores.turns(asha, "todo")] == [later["id"]]
    assert (await chores.turns(asha))[0]["due_date"] == clock.day(3)


async def test_moving_a_started_one_off_leaves_one_turn(flat, chores, clock):
    _, asha, _ = flat
    chore = await chores.add(asha, asha, repeat="once")
    [turn] = await chores.turns(asha)
    await chores.change(asha, turn, status="doing")
    await chores.edit(asha, chore, asha, repeat="once", start_date=clock.day(2))
    [moved] = (await chores.board(asha))["turns"]
    assert (moved["due_date"], moved["status"]) == (clock.day(2), "pending")


async def test_leaving_releases_started_turns_but_not_other_peoples(flat, chores):
    flat_id, asha, rahul = flat
    await chores.add(asha, rahul, asha)
    first, second = (await chores.turns(asha))[:2]
    await chores.change(rahul, first, status="doing")
    await chores.change(asha, second, status="doing")
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    turns = {t["id"]: t for t in (await chores.board(asha))["turns"]}
    assert (turns[first["id"]]["status"], turns[first["id"]]["assignee"]["name"]) == (
        "pending", "Asha")
    assert turns[second["id"]]["status"] == "doing"


async def test_starting_together_lets_one_person_win(flat, chores):
    _, asha, rahul = flat
    await chores.add(asha)
    turn = (await chores.turns(asha))[0]
    path = f"{chores.base}/chore-turns/{turn['id']}"
    results = await asyncio.gather(
        *(p.client.patch(path, headers=p.headers, json={"status": "doing"}) for p in (asha, rahul))
    )
    assert sorted(r.status_code for r in results) == [200, 409]
