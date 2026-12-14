"""Line-aware code chunking.

Splits a file into chunks of roughly ``chunk_size`` characters with ``overlap``
characters repeated between neighbours, always cutting on line boundaries (a single
line longer than ``chunk_size`` is hard-split) and preferring to cut at a blank line
so functions/blocks stay together. Every chunk records the 1-based line range it
covers, which is what citations are built from.
"""

from __future__ import annotations

from dataclasses import dataclass

# A chunk must be at least this full before we back up to a blank line to cut it.
_MIN_FILL_FOR_BLANK_CUT = 0.5


@dataclass(frozen=True)
class ChunkData:
    file_path: str
    language: str
    chunk_index: int
    start_line: int
    end_line: int
    content: str

    def embedding_text(self) -> str:
        """Text that is embedded: includes the path so queries mentioning a file match."""
        return f"File: {self.file_path} (lines {self.start_line}-{self.end_line})\n{self.content}"


@dataclass(frozen=True)
class _Segment:
    line_no: int
    text: str


def _segments(content: str, chunk_size: int) -> list[_Segment]:
    lines = content.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()  # trailing newline is not an extra line
    segments: list[_Segment] = []
    for number, line in enumerate(lines, start=1):
        if len(line) <= chunk_size:
            segments.append(_Segment(number, line))
        else:  # minified / generated line: hard-split, all pieces keep the same line number
            for offset in range(0, len(line), chunk_size):
                segments.append(_Segment(number, line[offset : offset + chunk_size]))
    return segments


def chunk_text(
    file_path: str,
    content: str | None,
    language: str,
    *,
    chunk_size: int = 800,
    overlap: int = 100,
) -> list[ChunkData]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    if not 0 <= overlap < chunk_size:
        raise ValueError("overlap must be >= 0 and smaller than chunk_size")
    if not content or not content.strip():
        return []
    if "\x00" in content:  # binary file that slipped past the extension filter
        return []

    segments = _segments(content, chunk_size)
    chunks: list[ChunkData] = []
    start = 0
    total = len(segments)

    while start < total:
        end = start
        size = 0
        while end < total:
            added = len(segments[end].text) + (1 if end > start else 0)
            if end > start and size + added > chunk_size:
                break
            size += added
            end += 1

        if end < total:  # chunk was cut because it is full; try to cut at a blank line
            end = _prefer_blank_line_cut(segments, start, end, size, chunk_size)

        text = "\n".join(s.text for s in segments[start:end])
        if text.strip():
            chunks.append(
                ChunkData(
                    file_path=file_path,
                    language=language,
                    chunk_index=len(chunks),
                    start_line=segments[start].line_no,
                    end_line=segments[end - 1].line_no,
                    content=text,
                )
            )

        if end >= total:
            break
        start = _next_start(segments, start, end, overlap, chunk_size)

    return chunks


def _prefer_blank_line_cut(
    segments: list[_Segment], start: int, end: int, size: int, chunk_size: int
) -> int:
    if size < chunk_size * _MIN_FILL_FOR_BLANK_CUT:
        return end
    # Search backwards, but only in the second half of the chunk.
    running = size
    for i in range(end - 1, start, -1):
        running -= len(segments[i].text) + 1
        if running < chunk_size * _MIN_FILL_FOR_BLANK_CUT:
            break
        if not segments[i].text.strip():
            return i + 1  # include the blank line, start the next chunk after it
    return end


def _next_start(
    segments: list[_Segment], start: int, end: int, overlap: int, chunk_size: int
) -> int:
    """Index where the next chunk begins: step back over up to ``overlap`` characters.

    Guarantees progress: the next chunk always contains ``segments[end]`` (the first
    segment not yet covered), so the overlap is trimmed if it would crowd that out.
    """
    if overlap == 0:
        return end
    carried = 0
    next_start = end
    while next_start > start + 1:
        candidate = len(segments[next_start - 1].text) + 1
        if carried + candidate > overlap:
            break
        carried += candidate
        next_start -= 1
    # Drop overlap lines (oldest first) until the first uncovered segment fits too.
    while next_start < end and carried + len(segments[end].text) + 1 > chunk_size:
        carried -= len(segments[next_start].text) + 1
        next_start += 1
    return max(next_start, start + 1)
