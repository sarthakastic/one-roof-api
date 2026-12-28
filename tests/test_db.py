import asyncio
import os
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core import db
from app.models.registry import User

from .pooler import TransactionPooler

PORT = 16543


@pytest.fixture
async def pooler():
    url = make_url(os.environ["DATABASE_URL"])
    if url.password:
        pytest.skip("The stand-in pooler doesn't do passwords")
    user = url.username or os.environ["USER"]
    pooler = TransactionPooler(url.host or "localhost", url.port or 5432, user, url.database)
    server = await pooler.start(PORT)
    yield pooler, f"postgresql+asyncpg://{user}@127.0.0.1:{PORT}/{url.database}"
    server.close()
    for _, writer in pooler.idle:
        writer.close()


async def work(engine):
    """What many requests at once do: several statements in a transaction, reads, writes, rollbacks."""
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def request(n: int) -> None:
        async with sessions() as session:
            user = User(id=uuid.uuid4(), email=f"{uuid.uuid4().hex}@example.com", name=f"P{n}")
            session.add(user)
            await session.flush()
            assert await session.scalar(text("select name from users where id = :id"), {"id": user.id}) == f"P{n}"
            await (session.commit() if n % 2 else session.rollback())
            found = await session.get(User, user.id, populate_existing=True) if n % 2 else None
            assert bool(found) == bool(n % 2)

    for _ in range(3):
        await asyncio.gather(*(request(n) for n in range(12)))


async def test_works_through_a_transaction_pooler(pooler, monkeypatch):
    stand_in, url = pooler
    monkeypatch.setattr(db, "TRANSACTION_POOLER_PORT", PORT)
    engine = db.build_engine(url)
    try:
        await work(engine)
    finally:
        await engine.dispose()
    assert len(stand_in.used) > 1


async def test_the_normal_settings_would_fail_there(pooler):
    """Shows that the stand-in catches the problem."""
    engine = create_async_engine(pooler[1])
    try:
        with pytest.raises(Exception, match="prepared statement"):
            await work(engine)
    finally:
        await engine.dispose()


async def test_every_table_has_row_security(engine):
    """Supabase would otherwise let anyone with the public key read it."""
    async with engine.connect() as conn:
        open_tables = await conn.scalars(
            text(
                "select relname from pg_class where relnamespace = 'public'::regnamespace"
                " and relkind in ('r', 'p') and not relrowsecurity"
            )
        )
        assert list(open_tables) == []
