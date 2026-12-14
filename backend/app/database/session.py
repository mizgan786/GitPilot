"""Async SQLAlchemy engine / session factory."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

_SSL_MODES_THAT_ENABLE_TLS = {"require", "verify-ca", "verify-full", "prefer", "allow"}


def normalize_database_url(url: str) -> tuple[str, dict[str, Any]]:
    """Turn a standard ``postgresql://`` URL into an asyncpg URL + connect args.

    * ``postgres://`` / ``postgresql://`` / ``postgresql+psycopg://`` -> ``postgresql+asyncpg://``
    * libpq-style ``sslmode=...`` (used by hosted Postgres such as Neon/Supabase) is
      translated to asyncpg's ``ssl`` connect argument; ``channel_binding`` is dropped.
    """
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in {"postgres", "postgresql", "postgresql+psycopg", "postgresql+psycopg2"}:
        scheme = "postgresql+asyncpg"

    connect_args: dict[str, Any] = {}
    kept: list[tuple[str, str]] = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        if key == "sslmode":
            if value in _SSL_MODES_THAT_ENABLE_TLS:
                connect_args["ssl"] = True
        elif key == "channel_binding":
            continue
        else:
            kept.append((key, value))

    normalized = urlunsplit((scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))
    return normalized, connect_args


def create_engine(database_url: str, *, echo: bool = False, **kwargs: Any) -> AsyncEngine:
    url, connect_args = normalize_database_url(database_url)
    return create_async_engine(
        url, echo=echo, pool_pre_ping=True, connect_args=connect_args, **kwargs
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
