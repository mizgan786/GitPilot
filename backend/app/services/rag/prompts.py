"""Prompt construction. Wording preserved from the original ``ChatPromptBuilder``."""

from __future__ import annotations

from collections.abc import Sequence

from app.services.rag.types import RetrievedChunk

NO_MATCHES = "(no matching code chunks found)"
CONTEXT_SEPARATOR = "\n\n---\n\n"


def system_prompt(repository_full_name: str) -> str:
    return (
        f"You are DevPilot, an expert assistant for the {repository_full_name} codebase.\n"
        "Answer using ONLY the provided code context.\n"
        "If the context is insufficient, say you are unsure.\n"
        "Cite file paths and line ranges when relevant.\n"
        "Be concise and technical.\n"
    )


def user_prompt(code_context: str, question: str) -> str:
    return f"Code context:\n{code_context}\n\nUser question:\n{question}\n"


def format_context(chunks: Sequence[RetrievedChunk]) -> str:
    """Render retrieved chunks, each labelled with its file path and line range."""
    if not chunks:
        return NO_MATCHES
    blocks = [
        f"// File: {c.file_path} (lines {c.start_line}-{c.end_line})\n{c.content}" for c in chunks
    ]
    return CONTEXT_SEPARATOR.join(blocks)
