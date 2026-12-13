"""Async and sync SQLAlchemy engine/session factories."""

import os

from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

DATABASE_URL = os.getenv(
    "DATABASE_URL", "sqlite+aiosqlite:///./openjobjo.db"
)


def _derive_sync_url(async_url: str) -> str:
    """Convert an async DB URL to its synchronous equivalent.

    asyncpg uses ``ssl=require`` while psycopg2 (used by Alembic) expects the
    libpq spelling ``sslmode=require``. Translate that query parameter so the
    same ``DATABASE_URL`` works for both engines.
    """
    url = make_url(async_url)
    query = dict(url.query)
    ssl_mode = query.pop("ssl", None)
    if ssl_mode is not None and "sslmode" not in query:
        query["sslmode"] = ssl_mode

    drivername = url.drivername.replace("+aiosqlite", "").replace("+asyncpg", "")
    return url.set(drivername=drivername, query=query).render_as_string(
        hide_password=False
    )


SYNC_DATABASE_URL = _derive_sync_url(DATABASE_URL)

DB_CONNECT_TIMEOUT_SECONDS = float(os.getenv("DB_CONNECT_TIMEOUT_SECONDS", "10"))

_is_sqlite = "sqlite" in DATABASE_URL
_is_memory = DATABASE_URL in ("sqlite+aiosqlite://", "sqlite+aiosqlite:///")

# Exposed for startup logic: SQLite (local/tests) creates tables automatically,
# while PostgreSQL (Supabase) must be migrated exclusively via Alembic.
DATABASE_IS_SQLITE = _is_sqlite


def _pool_kwargs(is_sqlite: bool) -> dict:
    """Pool options: recycle stale managed-Postgres connections before use.

    Supabase's pooler drops idle connections; ``pool_pre_ping`` lets SQLAlchemy
    transparently replace a dead connection instead of failing the request.
    SQLite keeps its default pool behavior.
    """
    return {} if is_sqlite else {"pool_pre_ping": True}


# ---------------------------------------------------------------------------
# Async engine (used by FastAPI routes)
# ---------------------------------------------------------------------------
if _is_memory:
    # In-memory SQLite: use a shared-cache URI so both async and sync engines
    # see the same database.  StaticPool keeps the connection alive.
    _actual_async_url = "sqlite+aiosqlite:///file:test_db?mode=memory&cache=shared&uri=true"
    engine = create_async_engine(
        _actual_async_url,
        echo=False,
        poolclass=StaticPool,
    )
else:
    engine = create_async_engine(
        DATABASE_URL,
        echo=False,
        # Fail fast instead of hanging a request when the DB is unreachable.
        connect_args={} if _is_sqlite else {"timeout": DB_CONNECT_TIMEOUT_SECONDS},
        **_pool_kwargs(_is_sqlite),
    )

async_session_factory = async_sessionmaker(engine, expire_on_commit=False)

# ---------------------------------------------------------------------------
# Sync engine (used by background campaign worker thread)
# ---------------------------------------------------------------------------
if _is_memory:
    _actual_sync_url = "sqlite:///file:test_db?mode=memory&cache=shared&uri=true"
    sync_engine = create_engine(
        _actual_sync_url,
        echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
else:
    sync_engine = create_engine(
        SYNC_DATABASE_URL,
        echo=False,
        # A worker thread stuck on a dead connection would never finish its job.
        connect_args=(
            {"check_same_thread": False}
            if _is_sqlite
            else {"connect_timeout": int(DB_CONNECT_TIMEOUT_SECONDS)}
        ),
        **_pool_kwargs(_is_sqlite),
    )

sync_session_factory = sessionmaker(sync_engine, expire_on_commit=False)
