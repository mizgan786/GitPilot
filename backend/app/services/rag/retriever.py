"""Retrieval step of the RAG pipeline."""

from __future__ import annotations

import logging
import uuid

from langchain_core.embeddings import Embeddings
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.rag.citations import citations_from_chunks
from app.services.rag.prompts import format_context
from app.services.rag.types import RetrievedContext
from app.services.rag.vector_store import PgVectorStore

logger = logging.getLogger(__name__)


class CodeContextRetriever:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        embeddings: Embeddings,
        vector_store: PgVectorStore,
        top_k: int = 8,
    ) -> None:
        self._session_factory = session_factory
        self._embeddings = embeddings
        self._store = vector_store
        self._top_k = top_k

    async def retrieve(
        self, *, repository_id: uuid.UUID, user_id: uuid.UUID, question: str
    ) -> RetrievedContext:
        query_vector = await self._embeddings.aembed_query(question)
        async with self._session_factory() as session:
            chunks = await self._store.similarity_search(
                session,
                repository_id=repository_id,
                user_id=user_id,
                query_vector=query_vector,
                k=self._top_k,
            )
        logger.debug("Retrieved %s chunks for repository %s", len(chunks), repository_id)
        return RetrievedContext(
            chunks=chunks,
            citations=citations_from_chunks(chunks),
            context_text=format_context(chunks),
        )
