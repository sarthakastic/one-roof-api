import asyncio
import os

os.environ.update(
    DATABASE_URL=os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://localhost/flatops_test"),
    SUPABASE_URL="https://test-project.supabase.co",
    SEND_SMS_HOOK_SECRET="v1,whsec_dGVzdC1ob29rLXNlY3JldC1mb3ItZmxhdG9wcw==",
    SUPABASE_SECRET_KEY="test-secret-key",
    SHOW_API_DOCS="false",
    REQUESTS_PER_MINUTE="300",
    CLIENT_IP_HEADER="",
    WA_GRAPH_VERSION="v23.0",
    WA_PHONE_NUMBER_ID="1234567890",
    WA_BUSINESS_ACCOUNT_ID="555",
    WA_ACCESS_TOKEN="test-token",
    WA_APP_SECRET="test-app-secret",
    WA_VERIFY_TOKEN="test-verify-token",
    TELEGRAM_BOT_TOKEN="123:test-bot-token",
    CORS_ORIGINS="https://flat.example,http://localhost:3000",
    GEMINI_API_KEY="test-gemini-key",
    GEMINI_MODEL="gemini-test",
    AI_DAILY_LIMIT="3",
    AI_ASSISTANT_DAILY_LIMIT="3",
    AI_VOICE_DAILY_LIMIT="3",
    DEMO_DAILY_LIMIT="3",
    DEMO_CHANGE_LIMIT="20",
    DEMO_AI_LIMIT="2",
    DEMO_AI_TOTAL_LIMIT="3",
    ALLOWED_COUNTRY_CODES="+91",
)

import time
import uuid
from types import SimpleNamespace

import httpx
import jwt
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric import ec
from sqlalchemy import text

from app.core import security
from app.core.db import get_engine, get_sessionmaker
from app.main import create_app
from app.models.registry import Base, User
from app.modules.workspaces.service import add_member, lock_workspace

ISSUER = "https://test-project.supabase.co/auth/v1"
_private_key = ec.generate_private_key(ec.SECP256R1())


class FakeJWKClient:
    def get_signing_key_from_jwt(self, token: str):
        return SimpleNamespace(key=_private_key.public_key())


@pytest.fixture(autouse=True)
def fake_jwks(monkeypatch):
    monkeypatch.setattr(security, "get_jwks_client", lambda: FakeJWKClient())


def make_token(
    sub: uuid.UUID | str | None = None,
    phone: str = "919812345678",
    *,
    email: str = "",
    guest: bool = False,
    aud: str = "authenticated",
    iss: str = ISSUER,
    expires_in: int = 3600,
    key=None,
) -> str:
    now = int(time.time())
    claims = {
        "sub": str(sub or uuid.uuid4()),
        "phone": phone,
        "email": email,
        "aud": aud,
        "iss": iss,
        "role": "authenticated",
        "is_anonymous": guest,
        "iat": now,
        "exp": now + expires_in,
    }
    return jwt.encode(claims, key or _private_key, algorithm="ES256")


@pytest.fixture(scope="session")
async def engine():
    engine = get_engine()
    # The schema is wiped below, so never run against anything but a test database.
    assert "test" in (engine.url.database or ""), "TEST_DATABASE_URL must name a test database"
    async with engine.begin() as conn:
        await conn.execute(text("DROP SCHEMA public CASCADE"))
        await conn.execute(text("CREATE SCHEMA public"))
    # Migrations rather than create_all, so triggers are tested too.
    await asyncio.to_thread(command.upgrade, Config("alembic.ini"), "head")
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def clean_db(engine):
    yield
    tables = ", ".join(t.name for t in Base.metadata.sorted_tables)
    async with engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} CASCADE"))


@pytest.fixture
async def client():
    transport = httpx.ASGITransport(app=create_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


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


@pytest.fixture
async def flat(person):
    """A flat with an admin (Asha) and a member (Rahul)."""
    asha, rahul = await person("Asha"), await person("Rahul")
    created = await asha.call("POST", "/workspaces", 201, json=FLAT)
    await join(created["id"], rahul)
    return created["id"], asha, rahul
