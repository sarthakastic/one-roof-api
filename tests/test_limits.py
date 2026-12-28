import httpx
import pytest

from app.core import rate_limit
from app.core.config import get_settings
from app.main import create_app
from app.modules.chores import service as chores
from app.modules.workspaces import service as workspaces

from .conftest import FLAT


@pytest.fixture
def make_client(monkeypatch):
    # The clock stands still, so a test can't straddle two minutes.
    clock = {"now": 6000.0}
    monkeypatch.setattr(rate_limit.time, "monotonic", lambda: clock["now"])

    def make(**settings):
        for name, value in settings.items():
            monkeypatch.setattr(get_settings(), name, value)
        transport = httpx.ASGITransport(app=create_app())
        return httpx.AsyncClient(transport=transport, base_url="http://test"), clock

    return make


async def test_too_many_requests(make_client):
    client, clock = make_client(requests_per_minute=2)
    async with client:
        origin = {"Origin": "http://localhost:3000"}
        for _ in range(2):
            assert (await client.get("/me", headers=origin)).status_code == 401
        blocked = await client.get("/me", headers=origin)
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"] == "60"
        # Without this the browser would report a CORS error instead of the message.
        assert "access-control-allow-origin" in blocked.headers
        # Signed calls from Supabase and Meta are never held back.
        assert (await client.post("/webhooks/whatsapp")).status_code != 429
        clock["now"] += 60
        assert (await client.get("/me")).status_code == 401


async def test_addresses_are_counted_separately_behind_a_proxy(make_client):
    client, _ = make_client(requests_per_minute=1, client_ip_header="cf-connecting-ip")
    async with client:
        for address, expected in [("1.1.1.1", 401), ("2.2.2.2", 401), ("1.1.1.1", 429)]:
            r = await client.get("/me", headers={"cf-connecting-ip": address})
            assert r.status_code == expected


@pytest.mark.parametrize(("shown", "expected"), [(False, 404), (True, 200)])
async def test_api_docs_are_hidden_unless_turned_on(make_client, shown, expected):
    client, _ = make_client(show_api_docs=shown)
    async with client:
        for path in ("/docs", "/openapi.json"):
            assert (await client.get(path)).status_code == expected


CHORE = {"title": "Dishes", "repeat": "daily"}


async def test_one_person_cant_make_endless_changes(flat, monkeypatch):
    flat_id, asha, rahul = flat
    # Rahul's only entry so far is joining.
    monkeypatch.setattr(get_settings(), "daily_change_limit", 3)
    path = f"/workspaces/{flat_id}/requests"
    favor = await rahul.call("POST", path, 201, json={"title": "Milk"})
    await rahul.call("POST", path, 201, json={"title": "Eggs"})
    refused = await rahul.call("POST", path, 429, json={"title": "Bread"})
    assert "tomorrow" in refused["detail"]
    await rahul.call("PATCH", f"{path}/{favor['id']}", 429, json={"action": "cancel"})
    await rahul.call("POST", "/workspaces", 429, json=FLAT)
    # Others aren't affected, and reading and leaving still work.
    await asha.call("POST", path, 201, json={"title": "Bread"})
    await rahul.call("GET", path)
    await rahul.call("DELETE", f"/workspaces/{flat_id}/members/{rahul.id}", 204)


async def test_flats_per_person(person, monkeypatch):
    monkeypatch.setattr(workspaces, "MAX_FLATS", 2)
    asha = await person("Asha")
    first = await asha.call("POST", "/workspaces", 201, json=FLAT)
    await asha.call("POST", "/workspaces", 201, json=FLAT)
    await asha.call("POST", "/workspaces", 409, json=FLAT)
    await asha.call("DELETE", f"/workspaces/{first['id']}/members/{asha.id}", 204)
    await asha.call("POST", "/workspaces", 201, json=FLAT)


async def test_a_full_flat_takes_nobody_else(flat, person, monkeypatch):
    flat_id, asha, _ = flat
    code = (await asha.call("POST", f"/workspaces/{flat_id}/invite"))["code"]
    priya = await person("Priya")
    monkeypatch.setattr(workspaces, "MAX_PEOPLE", 2)
    assert (await priya.call("POST", f"/invites/{code}/join", 409))["detail"] == "This flat is full"
    # People who already live there can still open the link.
    await asha.call("POST", f"/invites/{code}/join")


async def test_repeating_chores_per_flat(flat, monkeypatch):
    flat_id, asha, _ = flat
    monkeypatch.setattr(chores, "MAX_REPEATING", 1)
    today = (await asha.call("GET", f"/workspaces/{flat_id}/chores"))["today"]
    path, daily = f"/workspaces/{flat_id}/chores", CHORE | {"start_date": today}
    dishes = await asha.call("POST", path, 201, json=daily)
    await asha.call("POST", path, 409, json=daily)
    once = await asha.call("POST", path, 201, json=daily | {"repeat": "once"})
    await asha.call("PUT", f"{path}/{once['id']}", 409, json=daily)
    await asha.call("PUT", f"{path}/{dishes['id']}", json=daily | {"title": "Bartan"})
