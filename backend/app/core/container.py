"""Wires services together. Built once at startup; tests can inject fakes."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from langchain_core.embeddings import Embeddings
from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.agents.chat_graph import build_chat_graph
from app.agents.deps import ChatGraphDeps
from app.core.config import Settings
from app.core.encryption import TokenCipher
from app.core.errors import ServiceUnavailableError
from app.database.session import create_engine, create_session_factory
from app.services.chat_service import ChatService
from app.services.github.client import GitHubClient
from app.services.indexing.service import IndexingService
from app.services.rag.retriever import CodeContextRetriever
from app.services.rag.vector_store import PgVectorStore
from app.services.repo_service import RepoService
from app.services.user_service import UserService

logger = logging.getLogger(__name__)


class _LazyEmbeddings(Embeddings):
    """Builds the OpenAI embeddings client on first use so the app can boot (and serve
    auth/repo endpoints) without an API key; embedding calls then fail with a clear 503."""

    def __init__(self, factory: Callable[[], Embeddings]) -> None:
        self._factory = factory
        self._instance: Embeddings | None = None

    def _get(self) -> Embeddings:
        if self._instance is None:
            self._instance = self._factory()
        return self._instance

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._get().embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._get().embed_query(text)

    async def aembed_documents(self, texts: list[str]) -> list[list[float]]:
        return await self._get().aembed_documents(texts)

    async def aembed_query(self, text: str) -> list[float]:
        return await self._get().aembed_query(text)


def openai_embeddings_factory(settings: Settings) -> Callable[[], Embeddings]:
    def factory() -> Embeddings:
        if settings.openai_api_key is None:
            raise ServiceUnavailableError("OpenAI is not configured (OPENAI_API_KEY is missing)")
        from langchain_openai import OpenAIEmbeddings

        kwargs: dict = {}
        if settings.openai_embedding_model.startswith("text-embedding-3"):
            kwargs["dimensions"] = settings.embedding_dimensions
        return OpenAIEmbeddings(
            model=settings.openai_embedding_model,
            api_key=settings.openai_api_key,
            # Chunks are ~800 chars; skip the tiktoken pre-tokenisation (needs a download).
            check_embedding_ctx_length=False,
            **kwargs,
        )

    return factory


def openai_chat_model_factory(settings: Settings) -> Callable[[], BaseChatModel]:
    def factory() -> BaseChatModel:
        if settings.openai_api_key is None:
            raise ServiceUnavailableError("OpenAI is not configured (OPENAI_API_KEY is missing)")
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.openai_chat_model,
            api_key=settings.openai_api_key,
            streaming=True,
            timeout=settings.stream_timeout_seconds,
        )

    return factory


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine
    session_factory: async_sessionmaker[AsyncSession]
    cipher: TokenCipher
    github: GitHubClient
    users: UserService
    repos: RepoService
    indexing: IndexingService
    chat: ChatService
    vector_store: PgVectorStore

    async def aclose(self) -> None:
        await self.indexing.shutdown()
        await self.github.aclose()
        await self.engine.dispose()


def build_container(
    settings: Settings,
    *,
    embeddings: Embeddings | None = None,
    chat_model_factory: Callable[[], BaseChatModel] | None = None,
    github: GitHubClient | None = None,
    engine: AsyncEngine | None = None,
) -> Container:
    engine = engine or create_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    cipher = TokenCipher(settings.token_encryption_key.get_secret_value())

    github = github or GitHubClient(
        base_url=settings.github_api_base_url,
        client_id=settings.github_client_id,
        client_secret=(
            settings.github_client_secret.get_secret_value() if settings.github_client_secret else None
        ),
        max_repo_pages=settings.github_max_repo_pages,
        max_retries=settings.github_max_retries,
    )
    embeddings = embeddings or _LazyEmbeddings(openai_embeddings_factory(settings))
    chat_model_factory = chat_model_factory or openai_chat_model_factory(settings)

    vector_store = PgVectorStore()
    users = UserService(cipher, settings.session_expire_days)
    repos = RepoService(github, users)
    indexing = IndexingService(
        settings=settings,
        session_factory=session_factory,
        github=github,
        cipher=cipher,
        embeddings=embeddings,
        vector_store=vector_store,
    )
    retriever = CodeContextRetriever(
        session_factory=session_factory,
        embeddings=embeddings,
        vector_store=vector_store,
        top_k=settings.rag_top_k,
    )
    graph_deps = ChatGraphDeps(
        session_factory=session_factory, retriever=retriever, chat_model_factory=chat_model_factory
    )
    chat = ChatService(
        session_factory=session_factory,
        graph=build_chat_graph(),
        graph_deps=graph_deps,
        stream_timeout_seconds=settings.stream_timeout_seconds,
    )
    return Container(
        settings=settings,
        engine=engine,
        session_factory=session_factory,
        cipher=cipher,
        github=github,
        users=users,
        repos=repos,
        indexing=indexing,
        chat=chat,
        vector_store=vector_store,
    )
