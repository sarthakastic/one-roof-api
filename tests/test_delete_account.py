import uuid

import httpx
import pytest
import respx
from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.modules.availability.models import AwayPeriod
from app.modules.users.models import User, UserIntegration
from app.modules.workspaces.models import Workspace
from tests.conftest import FLAT


@pytest.fixture
def supabase():
    with respx.mock(assert_all_called=False) as mock:
        yield mock.delete(url__startswith="https://test-project.supabase.co/auth/v1/admin/users/").mock(
            return_value=httpx.Response(200, json={})
        )


async def load(model, id_):
    async with get_sessionmaker()() as db:
        return await db.get(model, uuid.UUID(id_))


async def test_member_deletes_their_account(flat, supabase):
    flat_id, asha, rahul = flat
    today = (await rahul.call("GET", f"/workspaces/{flat_id}/availability"))["today"]
    await rahul.call(
        "POST",
        f"/workspaces/{flat_id}/availability/away",
        json={"starts_on": today, "ends_on": today, "note": "Hospital", "cover_chores": False},
        expect=201,
    )
    await rahul.call("DELETE", "/me", 204)

    request = supabase.calls.last.request
    assert request.url.path.endswith(f"/admin/users/{rahul.id}")
    assert request.headers["apikey"] == "test-secret-key"

    gone = await load(User, rahul.id)
    assert (gone.name, gone.phone, gone.email, gone.phone_verified_at) == (None, None, None, None)
    assert gone.deleted_at is not None
    async with get_sessionmaker()() as db:
        left = await db.scalars(
            select(UserIntegration).where(UserIntegration.user_id == uuid.UUID(rahul.id))
        )
        assert left.all() == []
        assert (await db.scalar(select(AwayPeriod))).note is None

    # The flat carries on, and its history still says who left.
    members = await asha.call("GET", f"/workspaces/{flat_id}/members")
    assert [m["name"] for m in members] == ["Asha"]
    history = await asha.call("GET", f"/workspaces/{flat_id}/history")
    assert any(
        i["action"] == "member.left" and i["data"]["actor_name"] == "Rahul" for i in history["items"]
    )
    # The old token is still valid for a while, but must not bring the account back.
    await rahul.call("GET", "/me", 401)


async def test_only_admin_must_hand_over_first(flat, supabase):
    flat_id, asha, rahul = flat
    alone = await asha.call("POST", "/workspaces", 201, json=FLAT | {"name": "Beach house"})
    error = await asha.call("DELETE", "/me", 409)
    assert "Sunrise 402" in error["detail"]
    assert not supabase.called
    # Nothing was half done.
    assert (await asha.call("GET", "/me"))["name"] == "Asha"
    flats = await asha.call("GET", "/workspaces")
    assert {f["id"] for f in flats["current"]} == {flat_id, alone["id"]}


async def test_last_person_archives_the_flat_and_its_address_goes(person, supabase):
    asha = await person("Asha")
    flat = await asha.call("POST", "/workspaces", 201, json=FLAT)
    await asha.call("DELETE", "/me", 204)
    workspace = await load(Workspace, flat["id"])
    assert workspace.archived_at is not None
    assert workspace.address is None


@pytest.mark.parametrize("failure", [httpx.Response(500), httpx.ConnectTimeout("slow")])
async def test_supabase_failure_changes_nothing(flat, supabase, failure):
    flat_id, asha, rahul = flat
    supabase.mock(side_effect=[failure])
    await rahul.call("DELETE", "/me", 502)
    assert (await rahul.call("GET", "/me"))["name"] == "Rahul"
    assert len(await asha.call("GET", f"/workspaces/{flat_id}/members")) == 2


async def test_login_already_removed_counts_as_done(person, supabase):
    asha = await person("Asha")
    supabase.mock(return_value=httpx.Response(404))
    await asha.call("DELETE", "/me", 204)


async def test_needs_the_secret_key(person, supabase, monkeypatch):
    asha = await person("Asha")
    monkeypatch.setattr(get_settings(), "supabase_secret_key", "")
    await asha.call("DELETE", "/me", 503)
    assert not supabase.called
