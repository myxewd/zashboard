"""Database engine/session helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool

from .config import AppConfig
from .models import Base, ConfigRow

UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC)


def ensure_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def isoformat_utc(value: datetime | None) -> str | None:
    dt = ensure_utc(value)
    if dt is None:
        return None
    return dt.isoformat().replace("+00:00", "Z")


def is_sqlite_url(url: str) -> bool:
    return url.startswith("sqlite")


def create_engine(config: AppConfig) -> AsyncEngine:
    url = config.database.url
    kwargs: dict[str, Any] = {"echo": config.database.echo}
    if is_sqlite_url(url):
        kwargs["connect_args"] = {"check_same_thread": False}
        if ":memory:" in url:
            kwargs["poolclass"] = StaticPool
    else:
        kwargs["pool_size"] = config.database.pool_size
        kwargs["max_overflow"] = max(2, config.database.pool_size)
        kwargs["pool_pre_ping"] = True
    return create_async_engine(url, **kwargs)


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def init_db(engine: AsyncEngine) -> None:
    """Create tables directly (used by tests and SQLite dev; production uses Alembic)."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await ensure_config_row(engine)


async def ensure_config_row(engine: AsyncEngine) -> None:
    """Insert the singleton config row if it does not exist."""
    dialect = engine.dialect.name
    async with engine.begin() as conn:
        if dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as pg_insert

            await conn.execute(pg_insert(ConfigRow).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
        elif dialect == "sqlite":
            from sqlalchemy.dialects.sqlite import insert as sqlite_insert

            await conn.execute(sqlite_insert(ConfigRow).values(id=1).on_conflict_do_nothing(index_elements=["id"]))
        else:  # pragma: no cover - defensive for other dialects
            row = await conn.get(ConfigRow, 1)
            if row is None:
                await conn.execute(ConfigRow.__table__.insert().values(id=1))


async def check_database(engine: AsyncEngine) -> None:
    """Raise if the database is not reachable / schema not present."""
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
        await conn.execute(text("SELECT revision FROM zashd_config WHERE id = 1"))
