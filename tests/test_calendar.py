from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.conftest import join


def day(offset=0):
    return (datetime.now(ZoneInfo("Asia/Kolkata")).date() + timedelta(days=offset)).isoformat()


class Flat:
    def __init__(self, flat_id):
        self.base = f"/workspaces/{flat_id}"

    async def add(self, who, expect=201, **over):
        body = {"title": "Friends over", "date": day(2), "time": "20:00", **over}
        return await who.call("POST", f"{self.base}/events", expect, json=body)

    async def see(self, who, first=0, last=7, expect=200):
        path = f"{self.base}/calendar?start={day(first)}&end={day(last)}"
        return await who.call("GET", path, expect)

    async def history(self, who):
        return (await who.call("GET", f"{self.base}/history"))["items"]


@pytest.fixture
def home(flat):
    return Flat(flat[0])


async def news(who):
    items = (await who.call("GET", "/notifications"))["items"]
    return [(n["action"], n["data"]["title"]) for n in items]


async def test_event_life(flat, home, person):
    _, asha, rahul = flat
    priya = await person("Priya")
    await join(flat[0], priya)
    event = await home.add(rahul, title=" Friends  over ", notes="Bring chairs")
    assert (event["title"], event["time"], event["can_edit"]) == ("Friends over", "20:00:00", True)
    path = f"{home.base}/events/{event['id']}"
    assert (await priya.call("GET", path))["can_edit"] is False

    # Only an admin or the person who added it.
    body = {"title": "Friends over", "date": day(3), "time": None, "notes": "Bring chairs"}
    await priya.call("PUT", path, 403, json=body)
    await priya.call("DELETE", path, 403)
    changed = await asha.call("PUT", path, json=body)
    assert (changed["date"], changed["time"]) == (day(3), None)
    await asha.call("PUT", path, json=body)
    await rahul.call("DELETE", path, 204)

    assert await news(priya) == [
        ("event.cancelled", "Friends over"),
        ("event.updated", "Friends over"),
        ("event.added", "Friends over"),
    ]
    assert await news(rahul) == [("event.updated", "Friends over")]
    history = await home.history(asha)
    assert history[1]["data"]["changes"] == ["date", "time"]
    assert "chairs" not in str(history)

    assert (await home.see(asha))["events"] == []
    assert (await asha.call("GET", path))["cancelled"] is True
    await asha.call("PUT", path, 409, json=body)
    await asha.call("DELETE", path, 409)


async def test_event_checks(flat, home, person):
    _, asha, _ = flat
    await home.add(asha, 422, date=day(-1))
    await home.add(asha, 422, date=day(400))
    await home.add(asha, 422, title=" ")
    event = await home.add(asha)
    stranger = await person("Stranger")
    await home.see(stranger, expect=404)
    await stranger.call("GET", f"{home.base}/events/{event['id']}", 404)
    await home.see(asha, 0, 63, 422)
    await home.see(asha, 1, 0, 422)


async def test_everything_in_the_range(flat, home):
    _, asha, rahul = flat
    chore = {"title": "Dishes", "repeat": "daily", "start_date": day(), "people": [asha.id]}
    dishes = await asha.call("POST", f"{home.base}/chores", 201, json=chore)
    await home.add(asha, title="Plumber", time="16:00")
    await home.add(asha, title="Landlord", time=None)
    await home.add(asha, title="Later", date=day(9))
    for title, needed_by in (("Parcel", day(1)), ("Whenever", None), ("Dropped", day(1))):
        body = {"title": title, "needed_by": needed_by, "needed_time": needed_by and "17:00"}
        favor = await rahul.call("POST", f"{home.base}/requests", 201, json=body)
    await rahul.call("PATCH", f"{home.base}/requests/{favor['id']}", json={"action": "cancel"})
    trip = {"starts_on": day(5), "ends_on": day(20), "note": "Goa"}
    await rahul.call("POST", f"{home.base}/availability/away", 201, json=trip)

    seen = await home.see(asha)
    assert seen["today"] == day()
    # All-day events first, then by time.
    assert [e["title"] for e in seen["events"]] == ["Landlord", "Plumber"]
    assert [t["date"] for t in seen["turns"]] == [day(i) for i in range(8)]
    assert [(f["title"], f["requester"]["name"]) for f in seen["favors"]] == [("Parcel", "Rahul")]
    assert seen["favors"][0]["time"] == "17:00:00"
    assert [(t["person"]["name"], t["ends_on"]) for t in seen["trips"]] == [("Rahul", day(20))]

    # What was done stays on the calendar under whoever did it, even once the chore is archived.
    turns = seen["turns"]
    for turn, new in ((turns[0], "done"), (turns[1], "skipped")):
        path = f"{home.base}/chore-turns/{turn['id']}"
        await rahul.call("PATCH", path, json={"status": new})
    await asha.call("DELETE", f"{home.base}/chores/{dishes['id']}", 204)
    [left] = (await home.see(asha))["turns"]
    assert (left["status"], left["person"]["name"]) == ("done", "Rahul")
    assert left["chore_id"] is None
