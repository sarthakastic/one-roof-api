import asyncio
import os

os.environ.update(
    DATABASE_URL=os.environ.get("TEST_DATABASE_URL", "postgresql+asyncpg://localhost/flatops_test"),
    SUPABASE_URL="https://test-project.supabase.co",
    SEND_SMS_HOOK_SECRET="v1,whsec_dGVzdC1ob29rLXNlY3JldC1mb3ItZmxhdG9wcw==",
    WA_GRAPH_VERSION="v23.0",
    WA_PHONE_NUMBER_ID="1234567890",
    WA_ACCESS_TOKEN="test-token",
    WA_APP_SECRET="test-app-secret",
    WA_VERIFY_TOKEN="test-verify-token",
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
from app.core.db import get_engine
from app.main import create_app
from app.models.registry import Base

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
    aud: str = "authenticated",
    iss: str = ISSUER,
    expires_in: int = 3600,
    key=None,
) -> str:
    now = int(time.time())
    claims = {
        "sub": str(sub or uuid.uuid4()),
        "phone": phone,
        "aud": aud,
        "iss": iss,
        "role": "authenticated",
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
