import uuid
from collections.abc import AsyncIterator

from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings

# Supabase's transaction pooler. It lends out a database connection for one transaction at a time.
TRANSACTION_POOLER_PORT = 6543

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def build_engine(url: str) -> AsyncEngine:
    # hide_parameters keeps what people typed out of error messages.
    if make_url(url).port != TRANSACTION_POOLER_PORT:
        return create_async_engine(url, pool_pre_ping=True, hide_parameters=True)
    # The pooler already keeps connections open, so this process keeps none. Prepared statements
    # can't be reused, because the next transaction may run on another connection. The ones a
    # transaction does make need unique names, so they don't clash with someone else's.
    return create_async_engine(
        url,
        poolclass=NullPool,
        hide_parameters=True,
        connect_args={
            "statement_cache_size": 0,
            "prepared_statement_cache_size": 0,
            "prepared_statement_name_func": lambda: f"s_{uuid.uuid4().hex}",
        },
    )


def get_engine() -> AsyncEngine:
    global _engine, _sessionmaker
    if _engine is None:
        _engine = build_engine(get_settings().database_url)
        _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    get_engine()
    assert _sessionmaker is not None
    return _sessionmaker


async def get_db() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session
