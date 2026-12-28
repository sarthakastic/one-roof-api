import uuid

import httpx
import pytest

from app.core import errors
from app.core.deps import DbSession, get_current_user
from app.main import create_app
from app.modules.users.models import User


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


HUGE = 10**30


@pytest.mark.parametrize(
    ("method", "path", "given", "expected"),
    [
        ("GET", "/workspaces/{flat}/calendar", {"params": {"start": "9999-12-30", "end": "9999-12-31"}}, 200),
        ("GET", "/workspaces/{flat}/history", {"params": {"before": HUGE}}, 422),
        ("GET", "/notifications", {"params": {"before": HUGE}}, 422),
        ("POST", "/notifications/read", {"json": {"up_to": HUGE}}, 422),
        ("PATCH", "/me", {"json": {"name": "a\0b"}}, 422),
        ("POST", "/workspaces/{flat}/requests", {"json": {"title": "a\0b"}}, 422),
        ("POST", "/workspaces/{flat}/requests", {"json": {"title": "Milk", "notes": "a\0b"}}, 422),
        # Half a character, in a text and where a date belongs.
        ("POST", "/workspaces/{flat}/requests", {"content": rb'{"title":"\ud800"}'}, 422),
        ("POST", "/workspaces/{flat}/requests", {"content": rb'{"title":"Milk","needed_by":"\ud800"}'}, 422),
        ("POST", "/workspaces/{flat}/assistant", {"content": rb'{"messages":[{"role":"user","text":"\ud800"}]}'}, 422),
        ("POST", "/workspaces/{flat}/requests", {"content": b'{"title":"\xff"}'}, 400),
        ("GET", "/invites/a%00b", {}, 404),
        ("GET", "/webhooks/whatsapp?hub.mode=subscribe&hub.verify_token=%C3%A9&hub.challenge=1", {}, 403),
        ("POST", "/webhooks/whatsapp", {"headers": {"x-hub-signature-256": b"sha256=\xe9"}}, 401),
    ],
)
async def test_odd_input_is_refused_not_a_crash(client, flat, method, path, given, expected):
    flat_id, asha, _ = flat
    given = given | {"headers": asha.headers | {"content-type": "application/json"} | given.get("headers", {})}
    r = await client.request(method, path.format(flat=flat_id), **given)
    assert r.status_code == expected, r.text


async def test_refusals_dont_repeat_what_was_sent(client, flat):
    flat_id, asha, _ = flat
    r = await client.post(
        f"/workspaces/{flat_id}/requests", headers=asha.headers, json={"title": "x", "needed_by": "private"}
    )
    assert r.status_code == 422
    assert "private" not in r.text


async def test_database_errors_are_logged_without_what_people_typed(caplog, engine, monkeypatch):
    # Running the migrations turns off loggers that already exist.
    monkeypatch.setattr(errors.logger, "disabled", False)
    app = create_app()

    async def crash(db: DbSession):
        for _ in range(2):
            db.add(User(id=uuid.uuid4(), email="private@example.com", phone="+919800000001"))
        await db.flush()

    app.dependency_overrides[get_current_user] = crash
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.get("/me")).status_code == 500

    log = caplog.text
    assert "GET /me: IntegrityError, code 23505" in log
    assert "in crash" in log  # where it happened
    assert "private@" not in log and "98000" not in log
