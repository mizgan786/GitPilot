"""Alembic environment (async engine). The URL comes from DATABASE_URL / backend/.env."""

from __future__ import annotations

import asyncio
import os

from alembic import context
from sqlalchemy.engine import Connection

from app.core.config import BACKEND_DIR
from app.database.base import Base
from app.database.session import create_engine, normalize_database_url
import app.models  # noqa: F401  (registers all tables on Base.metadata)

config = context.config
target_metadata = Base.metadata


def _database_url() -> str:
    # Do not require the app's secrets just to run migrations: read only DATABASE_URL.
    url = os.environ.get("DATABASE_URL")
    if not url:
        from dotenv import dotenv_values

        url = dotenv_values(BACKEND_DIR / ".env").get("DATABASE_URL")
    return url or "postgresql://gitpilot:gitpilot@localhost:5432/gitpilot"


def run_migrations_offline() -> None:
    url, _ = normalize_database_url(_database_url())
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_engine(_database_url())
    async with engine.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
