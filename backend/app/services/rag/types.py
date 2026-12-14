from __future__ import annotations

from dataclasses import dataclass, field

from app.schemas.chat import CitationDto


@dataclass(frozen=True)
class RetrievedChunk:
    file_path: str
    language: str | None
    chunk_index: int
    start_line: int
    end_line: int
    content: str
    distance: float  # cosine distance: 0 = identical, 2 = opposite


@dataclass(frozen=True)
class RetrievedContext:
    chunks: list[RetrievedChunk] = field(default_factory=list)
    citations: list[CitationDto] = field(default_factory=list)
    context_text: str = ""
