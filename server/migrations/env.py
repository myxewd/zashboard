"""Alembic environment: async engine, URL from programmatic attributes / env / config."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

SERVER_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = SERVER_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from zashd.models import Base  # noqa: E402

config = context.config
target_metadata = Base.metadata


def get_url() -> str:
    url = config.attributes.get("sqlalchemy_url")
    if url:
        return str(url)
    configured = config.get_main_option("sqlalchemy.url")
    if configured and "${" not in configured and "localhost:5432/zashd" not in configured:
        return configured
    env_url = os.environ.get("ZASHD_DATABASE_URL")
    if env_url:
        return env_url
    from zashd.config import load_config

    return load_config(os.environ.get("ZASHD_CONFIG") or "config.yaml").database.url


def run_migrations_offline() -> None:
    context.configure(
        url=get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    engine = create_async_engine(get_url(), poolclass=pool.NullPool)
    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
