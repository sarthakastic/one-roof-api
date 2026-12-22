import asyncio
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import update

from app.core.db import get_sessionmaker
from app.modules.invites.models import WorkspaceInvite
from tests.conftest import Person


async def invite_code(admin: Person, flat_id: str) -> str:
    return (await admin.call("POST", f"/workspaces/{flat_id}/invite"))["code"]


async def history(p: Person, flat_id: str) -> list[dict]:
    return (await p.call("GET", f"/workspaces/{flat_id}/history"))["items"]


async def expire_all() -> None:
    async with get_sessionmaker()() as db:
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        await db.execute(update(WorkspaceInvite).values(expires_at=past))
        await db.commit()


async def test_only_admins_manage_the_link(flat, person):
    flat_id, asha, rahul = flat
    url = f"/workspaces/{flat_id}/invite"
    outsider = await person("Outsider")
    for method in ("GET", "POST", "DELETE"):
        await rahul.call(method, url, 403)
        await outsider.call(method, url, 404)

    assert await asha.call("GET", url) is None
    created = await asha.call("POST", url)
    assert await asha.call("GET", url) == created
    left = datetime.fromisoformat(created["expires_at"]) - datetime.now(timezone.utc)
    assert timedelta(days=6, hours=23) < left <= timedelta(days=7)


async def test_one_active_link_even_when_created_at_once(flat):
    flat_id, asha, _ = flat
    codes = await asyncio.gather(*(invite_code(asha, flat_id) for _ in range(4)))
    assert len(set(codes)) == 1
    assert [i["action"] for i in await history(asha, flat_id)].count("invite.created") == 1


async def test_preview_works_logged_out_and_shows_only_two_names(flat, client):
    flat_id, asha, _ = flat
    r = await client.get(f"/invites/{await invite_code(asha, flat_id)}")
    assert r.status_code == 200
    assert r.json() == {
        "workspace_name": "Sunrise 402",
        "inviter_name": "Asha",
        "workspace_id": None,
    }


async def test_join_as_member_and_link_is_reusable(flat, person):
    flat_id, asha, _ = flat
    code = await invite_code(asha, flat_id)
    for name in ("Karan", "Aman"):
        p = await person(name)
        assert await p.call("POST", f"/invites/{code}/join") == {"workspace_id": flat_id}
        assert (await p.call("GET", f"/workspaces/{flat_id}"))["role"] == "member"
        latest = (await history(asha, flat_id))[0]
        assert (latest["action"], latest["data"]["actor_name"]) == ("member.joined", name)


async def test_joining_twice_at_once_is_one_stay(flat, person):
    flat_id, asha, _ = flat
    code = await invite_code(asha, flat_id)
    karan = await person("Karan")
    await asyncio.gather(*(karan.call("POST", f"/invites/{code}/join") for _ in range(4)))
    members = await asha.call("GET", f"/workspaces/{flat_id}/members")
    assert [m["name"] for m in members].count("Karan") == 1
    assert [i["data"]["actor_name"] for i in await history(asha, flat_id)].count("Karan") == 1


async def test_login_and_a_name_are_needed_to_join(flat, client, person):
    flat_id, asha, _ = flat
    code = await invite_code(asha, flat_id)
    assert (await client.post(f"/invites/{code}/join")).status_code == 401

    karan = await person("Karan")
    nameless = Person(client, uuid.uuid4(), "919700000001")
    await nameless.call("POST", f"/invites/{code}/join", 409)
    await karan.call("POST", f"/invites/{code}/join")


async def test_dead_links_explain_themselves(flat, person):
    flat_id, asha, rahul = flat
    karan = await person("Karan")
    assert "isn't valid" in (await karan.call("GET", "/invites/nope", 404))["detail"]

    code = await invite_code(asha, flat_id)
    await expire_all()
    for method, path in (("GET", ""), ("POST", "/join")):
        assert "expired" in (await karan.call(method, f"/invites/{code}{path}", 410))["detail"]

    fresh = await invite_code(asha, flat_id)
    assert fresh != code
    await asha.call("DELETE", f"/workspaces/{flat_id}/invite", 204)
    for method, path in (("GET", ""), ("POST", "/join")):
        assert "cancelled" in (await karan.call(method, f"/invites/{fresh}{path}", 410))["detail"]

    # Someone who lives there still gets taken to the flat.
    assert (await rahul.call("GET", f"/invites/{fresh}"))["workspace_id"] == flat_id
    assert (await rahul.call("POST", f"/invites/{fresh}/join"))["workspace_id"] == flat_id


async def test_removing_someone_cancels_the_link(flat):
    flat_id, asha, rahul = flat
    code = await invite_code(asha, flat_id)
    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await rahul.call("POST", f"/invites/{code}/join", 410)
    assert await asha.call("GET", f"/workspaces/{flat_id}/invite") is None


async def test_removal_and_rejoin_at_once_never_lets_them_back(flat):
    flat_id, asha, rahul = flat
    code = await invite_code(asha, flat_id)
    await asyncio.gather(
        asha.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204),
        rahul.client.post(f"/invites/{code}/join", headers=rahul.headers),
    )
    await rahul.call("GET", f"/workspaces/{flat_id}", 403)


async def test_leaving_then_rejoining_with_a_link(flat):
    flat_id, asha, rahul = flat
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)
    await rahul.call("PATCH", f"/workspaces/{flat_id}/membership", 204, json={"hidden": True})
    code = await invite_code(asha, flat_id)
    await rahul.call("POST", f"/invites/{code}/join")
    listed = await rahul.call("GET", "/workspaces")
    assert [w["id"] for w in listed["current"]] == [flat_id] and listed["past"] == []
    actions = [i["action"] for i in await history(rahul, flat_id)]
    assert actions.count("member.joined") == 2 and actions.count("member.left") == 1


async def test_archived_flat_cannot_be_joined(person):
    asha, karan = await person("Asha"), await person("Karan")
    flat = {"name": "Solo", "property_type": "pg", "city": "Pune", "resident_count": 1}
    flat_id = (await asha.call("POST", "/workspaces", 201, json=flat))["id"]
    code = await invite_code(asha, flat_id)
    await asha.call("DELETE", f"/workspaces/{flat_id}/members/{asha.id}", 204)
    await karan.call("POST", f"/invites/{code}/join", 410)


async def test_history_never_contains_the_code(flat):
    flat_id, asha, _ = flat
    code = await invite_code(asha, flat_id)
    await asha.call("DELETE", f"/workspaces/{flat_id}/invite", 204)
    entries = await history(asha, flat_id)
    assert [i["action"] for i in entries[:2]] == ["invite.cancelled", "invite.created"]
    assert code not in str(entries)
