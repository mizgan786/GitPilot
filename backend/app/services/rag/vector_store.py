"""pgvector-backed store for code chunk embeddings."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.code_chunk import EMBEDDING_DIMENSIONS, CodeChunkRow
from app.services.indexing.chunker import ChunkData
from app.services.rag.types import RetrievedChunk

logger = logging.getLogger(__name__)


class PgVectorStore:
    """All reads/writes are scoped by ``repository_id`` AND ``user_id``."""

    async def add_chunks(
        self,
        session: AsyncSession,
        *,
        repository_id: uuid.UUID,
        user_id: uuid.UUID,
        chunks: Sequence[ChunkData],
        vectors: Sequence[Sequence[float]],
    ) -> int:
        if len(chunks) != len(vectors):
            raise ValueError("chunks and vectors must have the same length")
        if not chunks:
            return 0
        rows = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            if len(vector) != EMBEDDING_DIMENSIONS:
                raise ValueError(
                    f"Embedding has {len(vector)} dimensions, expected {EMBEDDING_DIMENSIONS}"
                )
            rows.append(
                {
                    "id": uuid.uuid4(),
                    "repository_id": repository_id,
                    "user_id": user_id,
                    "file_path": chunk.file_path,
                    "language": chunk.language,
                    "chunk_index": chunk.chunk_index,
                    "start_line": chunk.start_line,
                    "end_line": chunk.end_line,
                    "content": chunk.content,
                    "embedding": list(vector),
                }
            )
        await session.execute(insert(CodeChunkRow), rows)
        return len(rows)

    async def delete_repository(self, session: AsyncSession, repository_id: uuid.UUID) -> int:
        result = await session.execute(
            delete(CodeChunkRow).where(CodeChunkRow.repository_id == repository_id)
        )
        return result.rowcount or 0

    async def similarity_search(
        self,
        session: AsyncSession,
        *,
        repository_id: uuid.UUID,
        user_id: uuid.UUID,
        query_vector: Sequence[float],
        k: int,
    ) -> list[RetrievedChunk]:
        """Top-``k`` chunks of ONE repository by cosine distance."""
        distance = CodeChunkRow.embedding.cosine_distance(list(query_vector)).label("distance")
        stmt = (
            select(CodeChunkRow, distance)
            .where(
                CodeChunkRow.repository_id == repository_id,
                CodeChunkRow.user_id == user_id,
            )
            .order_by(distance, CodeChunkRow.file_path, CodeChunkRow.chunk_index)
            .limit(k)
        )
        result = await session.execute(stmt)
        return [
            RetrievedChunk(
                file_path=row.file_path,
                language=row.language,
                chunk_index=row.chunk_index,
                start_line=row.start_line,
                end_line=row.end_line,
                content=row.content,
                distance=float(dist),
            )
            for row, dist in result.all()
        ]

    async def count(self, session: AsyncSession, repository_id: uuid.UUID) -> int:
        from sqlalchemy import func

        return (
            await session.execute(
                select(func.count()).select_from(CodeChunkRow).where(
                    CodeChunkRow.repository_id == repository_id
                )
            )
        ).scalar_one()
