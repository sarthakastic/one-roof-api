import asyncio
import uuid

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.db import get_sessionmaker
from app.modules.activity.models import ActivityLog
from app.modules.users.models import User
from app.modules.workspaces.models import Workspace, WorkspaceMember
from app.modules.workspaces.service import add_member, lock_workspace
from tests.conftest import make_token

FLAT = {
    "name": "Sunrise 402",
    "property_type": "apartment",
    "city": "Bengaluru",
    "resident_count": 3,
    "address": "12 MG Road",
}


class Person:
    """A logged-in user with shortcuts for calling the API."""

    def __init__(self, client, user_id: uuid.UUID, phone: str):
        self.client, self.id, self.phone = client, str(user_id), phone
        self.headers = {"Authorization": f"Bearer {make_token(user_id, phone)}"}

    async def call(self, method: str, path: str, expect: int = 200, **kwargs):
        r = await self.client.request(method, path, headers=self.headers, **kwargs)
        assert r.status_code == expect, r.text
        return r.json() if r.content else None


@pytest.fixture
def person(client):
    count = 0

    async def make(name: str) -> Person:
        nonlocal count
        count += 1
        p = Person(client, uuid.uuid4(), f"9198123456{count:02d}")
        await p.call("PATCH", "/me", json={"name": name})
        return p

    return make


async def join(flat_id: str, *people: Person) -> None:
    for p in people:
        async with get_sessionmaker()() as db:
            workspace = await lock_workspace(db, uuid.UUID(flat_id))
            await add_member(db, workspace, await db.get_one(User, uuid.UUID(p.id)))
            await db.commit()


async def actions(p: Person, flat_id: str) -> list[str]:
    page = await p.call("GET", f"/workspaces/{flat_id}/history")
    return [i["action"] for i in page["items"]]


@pytest.fixture
async def flat(person):
    """A flat with an admin (Asha) and a member (Rahul)."""
    asha, rahul = await person("Asha"), await person("Rahul")
    created = await asha.call("POST", "/workspaces", 201, json=FLAT)
    await join(created["id"], rahul)
    return created["id"], asha, rahul


async def test_create_makes_creator_admin(person):
    asha = await person("Asha")
    created = await asha.call("POST", "/workspaces", 201, json={**FLAT, "name": "  Sunrise   402 "})
    assert created["name"] == "Sunrise 402"
    assert created["role"] == "admin"
    assert created["timezone"] == "Asia/Kolkata"

    listed = await asha.call("GET", "/workspaces")
    assert [(w["name"], w["member_count"]) for w in listed["current"]] == [("Sunrise 402", 1)]
    assert listed["past"] == []


@pytest.mark.parametrize(
    "bad",
    [{"name": "  "}, {"name": "x" * 61}, {"resident_count": 0}, {"property_type": "castle"}],
)
async def test_create_validates(person, bad):
    asha = await person("Asha")
    await asha.call("POST", "/workspaces", 422, json={**FLAT, **bad})


async def test_outsiders_cannot_tell_a_flat_exists(flat, person):
    flat_id, asha, _ = flat
    outsider = await person("Outsider")
    for method, path, body in [
        ("GET", "", None),
        ("PATCH", "", {"name": "Hacked"}),
        ("GET", "/members", None),
        ("PATCH", f"/members/{asha.id}", {"role": "member"}),
        ("DELETE", f"/members/{asha.id}", None),
        ("GET", "/history", None),
        ("PATCH", "/membership", {"hidden": True}),
    ]:
        real = await outsider.call(method, f"/workspaces/{flat_id}{path}", 404, json=body)
        fake = await outsider.call(method, f"/workspaces/{uuid.uuid4()}{path}", 404, json=body)
        assert real == fake
    assert await outsider.call("GET", "/workspaces") == {"current": [], "past": []}


async def test_members_can_view_but_not_manage(flat):
    flat_id, asha, rahul = flat
    await rahul.call("GET", f"/workspaces/{flat_id}")
    await rahul.call("PATCH", f"/workspaces/{flat_id}", 403, json={"name": "Mine"})
    await rahul.call("PATCH", f"/workspaces/{flat_id}/members/{rahul.id}", 403, json={"role": "admin"})
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{asha.id}", 403)


async def test_member_list_never_contains_phones(flat):
    flat_id, asha, rahul = flat
    members = await asha.call("GET", f"/workspaces/{flat_id}/members")
    assert [(m["name"], m["role"]) for m in members] == [("Asha", "admin"), ("Rahul", "member")]
    assert "phone" not in members[0]
    assert rahul.phone not in str(members)


async def test_update_logs_changes_without_the_address(flat):
    flat_id, asha, _ = flat
    updated = await asha.call(
        "PATCH", f"/workspaces/{flat_id}", json={"name": "Moonrise", "address": "99 Secret Lane"}
    )
    assert (updated["name"], updated["address"]) == ("Moonrise", "99 Secret Lane")

    page = await asha.call("GET", f"/workspaces/{flat_id}/history")
    assert page["items"][0]["data"]["changes"] == {
        "name": {"from": "Sunrise 402", "to": "Moonrise"},
        "address": {},
    }
    assert "Secret" not in str(page) and "MG Road" not in str(page)

    # Saving without changes adds nothing to the history.
    before = await actions(asha, flat_id)
    await asha.call("PATCH", f"/workspaces/{flat_id}", json={"name": "Moonrise"})
    assert await actions(asha, flat_id) == before


async def test_only_address_can_be_cleared(flat):
    flat_id, asha, _ = flat
    assert (await asha.call("PATCH", f"/workspaces/{flat_id}", json={"address": ""}))["address"] is None
    await asha.call("PATCH", f"/workspaces/{flat_id}", 422, json={"name": None})


async def test_last_admin_must_hand_over_before_leaving(flat):
    flat_id, asha, rahul = flat
    asha_url, rahul_url = (f"/workspaces/{flat_id}/members/{p.id}" for p in (asha, rahul))
    await asha.call("DELETE", asha_url, 409)
    await asha.call("PATCH", asha_url, 409, json={"role": "member"})

    await asha.call("PATCH", rahul_url, json={"role": "admin"})
    await asha.call("DELETE", asha_url, 204)
    assert (await rahul.call("GET", f"/workspaces/{flat_id}"))["role"] == "admin"


async def test_two_admins_cannot_both_leave_at_once(flat, person):
    flat_id, asha, rahul = flat
    await join(flat_id, await person("Karan"))
    await asha.call("PATCH", f"/workspaces/{flat_id}/members/{rahul.id}", json={"role": "admin"})

    responses = await asyncio.gather(
        *(
            p.client.delete(f"/workspaces/{flat_id}/members/{p.id}", headers=p.headers)
            for p in (asha, rahul)
        )
    )
    assert sorted(r.status_code for r in responses) == [204, 409]


async def test_removed_member_keeps_history_up_to_that_moment(flat):
    flat_id, asha, rahul = flat
    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await asha.call("PATCH", f"/workspaces/{flat_id}", json={"name": "After Rahul", "city": "Pune"})

    page = await rahul.call("GET", f"/workspaces/{flat_id}/history")
    assert [i["action"] for i in page["items"]] == [
        "member.removed",
        "member.joined",
        "workspace.created",
    ]
    assert page["workspace_name"] == "Sunrise 402"
    assert page["left_reason"] == "removed" and page["left_at"]

    # The dashboard shows the flat as it was, too.
    [past] = (await rahul.call("GET", "/workspaces"))["past"]
    assert (past["name"], past["city"], past["hidden"]) == ("Sunrise 402", "Bengaluru", False)

    # Everything else is closed.
    await rahul.call("GET", f"/workspaces/{flat_id}", 403)
    await rahul.call("GET", f"/workspaces/{flat_id}/members", 403)
    await rahul.call("PATCH", f"/workspaces/{flat_id}", 403, json={"name": "x"})
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 403)


async def test_hiding_a_past_flat_affects_only_that_person(flat):
    flat_id, asha, rahul = flat
    url = f"/workspaces/{flat_id}/membership"
    await rahul.call("PATCH", url, 409, json={"hidden": True})  # still lives there

    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await rahul.call("PATCH", url, 204, json={"hidden": True})
    assert (await rahul.call("GET", "/workspaces"))["past"][0]["hidden"] is True
    assert len((await asha.call("GET", "/workspaces"))["current"]) == 1

    # Nothing was deleted, so it can come back.
    async with get_sessionmaker()() as db:
        stays = await db.scalars(select(WorkspaceMember))
        assert len(list(stays)) == 2
    await rahul.call("PATCH", url, 204, json={"hidden": False})
    assert (await rahul.call("GET", "/workspaces"))["past"][0]["hidden"] is False


async def test_rejoining_restores_access_and_keeps_both_stays(flat):
    flat_id, asha, rahul = flat
    await asha.call("PATCH", f"/workspaces/{flat_id}/members/{rahul.id}", json={"role": "admin"})
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await rahul.call("PATCH", f"/workspaces/{flat_id}/membership", 204, json={"hidden": True})
    await asha.call("PATCH", f"/workspaces/{flat_id}", json={"name": "While away"})
    await join(flat_id, rahul)

    listed = await rahul.call("GET", "/workspaces")
    assert len(listed["current"]) == 1 and listed["past"] == []
    assert listed["current"][0]["role"] == "member"  # old admin rights don't come back
    assert "workspace.updated" in await actions(rahul, flat_id)
    async with get_sessionmaker()() as db:
        stays = await db.scalars(
            select(WorkspaceMember).where(WorkspaceMember.user_id == uuid.UUID(rahul.id))
        )
        assert sorted(s.left_at is None for s in stays) == [False, True]


async def test_last_person_leaving_archives_the_flat(person):
    asha = await person("Asha")
    flat_id = (await asha.call("POST", "/workspaces", 201, json=FLAT))["id"]
    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{asha.id}", 204)

    listed = await asha.call("GET", "/workspaces")
    assert listed["current"] == [] and len(listed["past"]) == 1
    assert await actions(asha, flat_id) == ["workspace.archived", "member.left", "workspace.created"]
    async with get_sessionmaker()() as db:
        assert (await db.get_one(Workspace, uuid.UUID(flat_id))).archived_at is not None


async def test_history_keeps_old_names(flat):
    flat_id, asha, rahul = flat
    await rahul.call("PATCH", "/me", json={"name": "Rahul Sharma"})
    page = await asha.call("GET", f"/workspaces/{flat_id}/history")
    assert page["items"][0]["data"]["actor_name"] == "Rahul"


async def test_history_pages_without_gaps(flat):
    flat_id, asha, _ = flat
    for i in range(5):
        await asha.call("PATCH", f"/workspaces/{flat_id}", json={"name": f"Name {i}"})
    ids, before = [], None
    while True:
        params = {"limit": 3, **({"before": before} if before else {})}
        page = await asha.call("GET", f"/workspaces/{flat_id}/history", params=params)
        ids += [i["id"] for i in page["items"]]
        before = page["next_cursor"]
        if before is None:
            break
    assert len(ids) == len(set(ids)) == 7
    assert ids == sorted(ids, reverse=True)


@pytest.mark.parametrize(
    "statement", ["UPDATE activity_logs SET action = 'x'", "DELETE FROM activity_logs"]
)
async def test_history_cannot_be_changed(flat, statement):
    async with get_sessionmaker()() as db:
        with pytest.raises(DBAPIError, match="append-only"):
            await db.execute(text(statement))
        await db.rollback()
        assert await db.scalar(select(ActivityLog.id).limit(1)) is not None
