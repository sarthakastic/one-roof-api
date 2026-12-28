import httpx
import pytest

from app.core import rate_limit
from app.core.config import get_settings
from app.main import create_app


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
