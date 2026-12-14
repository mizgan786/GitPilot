from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from app.schemas.chat import CitationDto
from app.services.rag.types import RetrievedChunk


def citations_from_chunks(chunks: Iterable[RetrievedChunk]) -> list[CitationDto]:
    """One citation per distinct (file, line range), in relevance order."""
    seen: set[tuple[str, int, int]] = set()
    out: list[CitationDto] = []
    for chunk in chunks:
        key = (chunk.file_path, chunk.start_line, chunk.end_line)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            CitationDto(
                file_path=chunk.file_path,
                start_line=chunk.start_line,
                end_line=chunk.end_line,
                language=chunk.language,
            )
        )
    return out


def citations_to_json(citations: Iterable[CitationDto]) -> list[dict[str, Any]]:
    return [c.model_dump(by_alias=True) for c in citations]


def citations_from_json(raw: Any) -> list[CitationDto]:
    if not raw:
        return []
    result: list[CitationDto] = []
    for item in raw:
        try:
            result.append(CitationDto.model_validate(item))
        except ValueError:
            continue
    return result
