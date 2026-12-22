import httpx

from app.core.deps import get_current_user
from app.main import create_app


async def test_crash_keeps_cors_headers():
    app = create_app()

    async def crash():
        raise RuntimeError("secret detail")

    app.dependency_overrides[get_current_user] = crash
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        r = await client.patch(
            "/me", json={"name": "Pulak"}, headers={"Origin": "http://localhost:3000"}
        )

    assert r.status_code == 500
    assert r.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "secret detail" not in r.text
