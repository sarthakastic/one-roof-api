import asyncio
import uuid

import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import func, select

from app.core import security
from app.core.db import get_sessionmaker
from app.modules.users.models import User, UserIntegration
from app.modules.users.service import provision_user
from tests.conftest import make_token


def auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def count(model) -> int:
    async with get_sessionmaker()() as db:
        return await db.scalar(select(func.count()).select_from(model))


async def test_missing_token(client):
    r = await client.get("/me")
    assert r.status_code == 401


async def test_rejects_bad_tokens(client):
    other_key = ec.generate_private_key(ec.SECP256R1())
    bad = [
        make_token(expires_in=-10),
        make_token(aud="anon"),
        make_token(iss="https://evil.example.com/auth/v1"),
        make_token(key=other_key),
        "not-a-jwt",
    ]
    for token in bad:
        r = await client.get("/me", headers=auth(token))
        assert r.status_code == 401, token


async def test_unreachable_signing_keys_is_503_not_401(client, monkeypatch):
    class DownJWKClient:
        def get_signing_key_from_jwt(self, token):
            raise jwt.PyJWKClientConnectionError("down")

    monkeypatch.setattr(security, "get_jwks_client", lambda: DownJWKClient())
    r = await client.get("/me", headers=auth(make_token()))
    assert r.status_code == 503


async def test_rejects_token_without_phone(client):
    r = await client.get("/me", headers=auth(make_token(phone="")))
    assert r.status_code == 401


async def test_first_call_provisions_user_and_whatsapp(client):
    user_id = uuid.uuid4()
    r = await client.get("/me", headers=auth(make_token(user_id)))
    assert r.status_code == 200
    body = r.json()
    assert body["id"] == str(user_id)
    assert body["phone"] == "+919812345678"
    assert body["needs_profile"] is True
    assert body["whatsapp"]["opted_in"] is True
    assert body["whatsapp"]["verified_at"] is not None

    # Second call does not duplicate anything.
    r = await client.get("/me", headers=auth(make_token(user_id)))
    assert r.status_code == 200
    assert await count(User) == 1
    assert await count(UserIntegration) == 1


async def test_phone_change_syncs_user_and_integration(client):
    user_id = uuid.uuid4()
    await client.get("/me", headers=auth(make_token(user_id, "919812345678")))
    r = await client.get("/me", headers=auth(make_token(user_id, "919900011122")))
    assert r.json()["phone"] == "+919900011122"

    async with get_sessionmaker()() as db:
        integration = await db.scalar(select(UserIntegration))
        assert integration.external_id == "+919900011122"


async def test_patch_me_sets_name(client):
    token = make_token()
    r = await client.patch("/me", json={"name": "  Sarthak   Gupta "}, headers=auth(token))
    assert r.status_code == 200
    assert r.json()["name"] == "Sarthak Gupta"
    assert r.json()["needs_profile"] is False


async def test_patch_me_validates_name(client):
    token = make_token()
    for name in ["", "x" * 51]:
        r = await client.patch("/me", json={"name": name}, headers=auth(token))
        assert r.status_code == 422, name


async def test_first_requests_at_the_same_time_create_one_user(engine):
    """The first page after login calls several endpoints at once."""
    rounds, parallel = 60, 6  # the race is narrow, so give it many chances
    sessions = [get_sessionmaker()() for _ in range(parallel)]
    try:
        for i in range(rounds):
            # Connect first, so the calls below really do overlap.
            await asyncio.gather(*(db.execute(select(1)) for db in sessions))
            user_id, phone = uuid.uuid4(), f"+9198000000{i:02d}"
            # Let every call finish, so a failure can't leave a transaction open.
            results = await asyncio.gather(
                *(provision_user(db, user_id, phone) for db in sessions), return_exceptions=True
            )
            assert [r for r in results if isinstance(r, BaseException)] == []
    finally:
        for db in sessions:
            await db.close()
    assert await count(User) == await count(UserIntegration) == rounds
