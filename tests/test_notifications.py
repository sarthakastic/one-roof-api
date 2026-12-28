from datetime import datetime
from zoneinfo import ZoneInfo


async def ask(who, flat_id, title="Buy milk"):
    return await who.call("POST", f"/workspaces/{flat_id}/requests", 201, json={"title": title})


async def unread(who):
    return (await who.call("GET", "/notifications/unread"))["count"]


async def test_reading_leaves_newer_ones_and_other_people_alone(flat, person):
    flat_id, asha, rahul = flat
    for title in ("a", "b", "c"):
        await ask(asha, flat_id, title)
    assert (await unread(rahul), await unread(asha)) == (3, 0)

    items = (await rahul.call("GET", "/notifications"))["items"]
    assert [n["data"]["title"] for n in items] == ["c", "b", "a"]
    assert items[0]["data"]["workspace_name"] == "Sunrise 402"

    await asha.call("POST", "/notifications/read", json={"up_to": items[0]["id"]})
    assert await unread(rahul) == 3
    left = await rahul.call("POST", "/notifications/read", json={"up_to": items[1]["id"]})
    assert left == {"count": 1}
    items = (await rahul.call("GET", "/notifications"))["items"]
    assert [n["read_at"] is None for n in items] == [True, False, False]


async def test_pages(flat):
    flat_id, asha, rahul = flat
    for title in ("a", "b", "c"):
        await ask(asha, flat_id, title)
    first = await rahul.call("GET", "/notifications?limit=2")
    rest = await rahul.call("GET", f"/notifications?limit=2&before={first['next_cursor']}")
    assert [n["data"]["title"] for n in first["items"] + rest["items"]] == ["c", "b", "a"]
    assert rest["next_cursor"] is None


async def test_being_given_a_chore(flat):
    flat_id, asha, rahul = flat
    base, today = f"/workspaces/{flat_id}", datetime.now(ZoneInfo("Asia/Kolkata")).date()
    chore = {"title": "Bins", "repeat": "once", "start_date": today.isoformat()}
    await asha.call("POST", f"{base}/chores", 201, json={**chore, "people": [rahul.id]})
    await asha.call("POST", f"{base}/chores", 201, json={**chore, "people": [asha.id]})
    [note] = (await rahul.call("GET", "/notifications"))["items"]
    assert note["action"] == "chore.given"
    assert note["data"]["due_date"] == today.isoformat()

    # Handing it over tells the new person. Taking it yourself, or freeing it, tells nobody.
    turns = (await asha.call("GET", f"{base}/chores"))["turns"]
    turn = next(t for t in turns if t["assignee"]["name"] == "Rahul")
    for who, assignee in ((rahul, asha.id), (asha, None), (asha, asha.id)):
        path = f"{base}/chore-turns/{turn['id']}"
        await who.call("PATCH", path, json={"assignee_id": assignee})
    assert (await unread(asha), await unread(rahul)) == (1, 1)


async def test_being_removed_from_a_flat(flat):
    flat_id, asha, rahul = flat
    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    [note] = (await rahul.call("GET", "/notifications"))["items"]
    assert (note["action"], note["data"]["actor_name"]) == ("member.removed", "Asha")


async def test_needs_login(client):
    assert (await client.get("/notifications")).status_code == 401
