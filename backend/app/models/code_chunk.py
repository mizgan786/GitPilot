from __future__ import annotations

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base
from app.utils.time import utcnow

EMBEDDING_DIMENSIONS = 1536


class CodeChunkRow(Base):
    """One embedded slice of a source file.

    ``user_id`` is stored alongside ``repository_id`` so every retrieval can filter
    on both (defence in depth: a chunk can only ever be returned to its owner).

    No ANN (HNSW/IVFFlat) index is created on purpose: every query is filtered to a
    single repository, and an ANN index applied *before* the filter can return fewer
    than ``k`` rows (or none) when other repositories dominate the index. Exact
    cosine search over one repository's rows, found through the btree index on
    ``repository_id``, is accurate, tenant-isolated and fast at this scale.
    """

    __tablename__ = "code_chunks"
    __table_args__ = (Index("ix_code_chunks_repo_file", "repository_id", "file_path"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    repository_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("repositories.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    file_path: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str | None] = mapped_column(String(50))
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    start_line: Mapped[int] = mapped_column(Integer, nullable=False)
    end_line: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, server_default=func.now()
    )
