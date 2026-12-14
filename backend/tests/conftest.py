from __future__ import annotations

import os
import secrets
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from sqlalchemy import text

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://gitpilot:gitpilot@localhost:5432/gitpilot_test"
)

# Settings are validated at import time of app.main; give it safe test values first.
os.environ.setdefault("SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from app.core.config import Settings  # noqa: E402
from app.core.container import Container, build_container  # noqa: E402
from app.database.session import create_engine  # noqa: E402
from app.main import create_app  # noqa: E402
from app.services.github.client import GitHubClient  # noqa: E402
from tests.fakes import FakeEmbeddings, FakeGitHub, ScriptedChatModel  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def migrated_database() -> None:
    """Build the schema with the real Alembic migrations (also exercises downgrade/upgrade)."""
    env = {**os.environ, "DATABASE_URL": TEST_DATABASE_URL}
    for args in (["downgrade", "base"], ["upgrade", "head"]):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=BACKEND_DIR, env=env, capture_output=True, text=True,
        )
        if proc.returncode != 0:
            pytest.exit(
                "Could not migrate the TEST database. Start PostgreSQL with pgvector "
                "(`docker compose up -d db`), create the 'gitpilot_test' database and/or set "
                f"TEST_DATABASE_URL.\n\n{proc.stderr[-1500:]}",
                returncode=2,
            )


def make_settings(**overrides) -> Settings:
    values = dict(
        _env_file=None,
        environment="test",
        database_url=TEST_DATABASE_URL,
        secret_key=secrets.token_urlsafe(48),
        token_encryption_key=Fernet.generate_key().decode(),
        openai_api_key="sk-test-not-real",
        github_client_id="test-client-id",
        github_client_secret="test-client-secret",
        github_redirect_uri="http://localhost:3000/login/oauth2/code/github",
        frontend_url="http://localhost:3000",
        cors_allowed_origins="http://localhost:3000",
        github_api_delay_ms=0,
        github_max_retries=1,
    )
    values.update(overrides)
    return Settings(**values)


class Env:
    """Everything a test needs: the app, its container and the fakes behind it."""

    def __init__(self, container: Container, github: FakeGitHub, embeddings: FakeEmbeddings,
                 model: ScriptedChatModel, app, settings: Settings) -> None:
        self.container, self.github, self.embeddings = container, github, embeddings
        self.model, self.app, self.settings = model, app, settings
        self._clients: list[httpx.AsyncClient] = []

    def client(self) -> httpx.AsyncClient:
        c = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app, raise_app_exceptions=False),
            base_url="http://testserver",
        )
        self._clients.append(c)
        return c

    async def login(self, gh_id: int = 1, login: str = "octocat", name: str | None = "Octo Cat",
                    client: httpx.AsyncClient | None = None) -> httpx.AsyncClient:
        """Run the real OAuth flow (against the fake GitHub) and return a logged-in client."""
        client = client or self.client()
        code, _ = self.github.add_user(gh_id, login, name)
        start = await client.get("/oauth2/authorization/github")
        state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
        done = await client.get("/login/oauth2/code/github", params={"code": code, "state": state})
        assert done.status_code == 302 and done.headers["location"].endswith("/auth/callback"), done.headers
        return client

    async def aclose(self) -> None:
        for c in self._clients:
            await c.aclose()


@pytest_asyncio.fixture
async def env() -> AsyncIterator[Env]:
    settings = make_settings()
    github = FakeGitHub()
    embeddings = FakeEmbeddings()
    model = ScriptedChatModel()
    engine = create_engine(TEST_DATABASE_URL)
    async with engine.begin() as conn:
        await conn.execute(text("TRUNCATE TABLE users CASCADE"))

    github_client = GitHubClient(
        base_url=settings.github_api_base_url,
        client_id=settings.github_client_id,
        client_secret=settings.github_client_secret.get_secret_value(),
        max_retries=1,
        retry_base_delay=0,
        transport=github.transport(),
    )
    container = build_container(
        settings, embeddings=embeddings, chat_model_factory=lambda: model,
        github=github_client, engine=engine,
    )
    app = create_app(settings, container)
    test_env = Env(container, github, embeddings, model, app, settings)
    async with app.router.lifespan_context(app):
        yield test_env
    await test_env.aclose()


@pytest_asyncio.fixture
async def client(env: Env) -> httpx.AsyncClient:
    return env.client()


@pytest_asyncio.fixture
async def alice(env: Env) -> httpx.AsyncClient:
    return await env.login(1, "alice", "Alice A")


@pytest_asyncio.fixture
async def bob(env: Env) -> httpx.AsyncClient:
    return await env.login(2, "bob", "Bob B")


async def wait_for(predicate: Callable[[], Awaitable[bool]], timeout: float = 10.0) -> None:
    import asyncio

    deadline = asyncio.get_event_loop().time() + timeout
    while True:
        if await predicate():
            return
        if asyncio.get_event_loop().time() > deadline:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.02)
