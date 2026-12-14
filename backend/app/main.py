"""FastAPI entry point: ``uvicorn app.main:app``."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api import auth, chat, repos
from app.core.config import Settings, get_settings
from app.core.container import Container, build_container
from app.core.errors import register_exception_handlers
from app.core.logging import configure_logging

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.container = container or build_container(settings)
        c: Container = app.state.container
        if settings.openai_api_key is None:
            logger.warning("OPENAI_API_KEY is not set: indexing and chat will return 503 until it is.")
        if not settings.github_client_id or settings.github_client_secret is None:
            logger.warning("GitHub OAuth is not configured: login will return 503 until it is.")
        await c.indexing.recover_interrupted()
        try:
            yield
        finally:
            await c.aclose()

    app = FastAPI(title="GitPilot API", version="1.0.0", lifespan=lifespan)
    register_exception_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
        max_age=3600,
    )

    app.include_router(auth.oauth_router)
    app.include_router(auth.api_router)
    app.include_router(repos.router)
    app.include_router(chat.router)

    @app.get("/health", tags=["meta"])
    async def health() -> dict[str, str]:
        async with app.state.container.session_factory() as session:
            await session.execute(text("SELECT 1"))
        return {"status": "UP"}

    return app


# Module-level instance for ``uvicorn app.main:app``. Settings are validated here, so a
# missing/placeholder SECRET_KEY or TOKEN_ENCRYPTION_KEY stops startup with a clear message.
app = create_app()
