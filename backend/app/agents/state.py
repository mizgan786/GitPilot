from __future__ import annotations

import uuid
from typing import Any, TypedDict

from app.schemas.chat import CitationDto
from app.services.rag.types import RetrievedChunk


class ChatState(TypedDict, total=False):
    """State flowing through the chat graph. Each node returns a partial update."""

    # inputs
    user_id: uuid.UUID
    repository_id: uuid.UUID
    session_id: uuid.UUID
    question: str
    # filled by validate_session
    repository_full_name: str
    user_message: dict[str, Any]
    # filled by retrieve_context
    documents: list[RetrievedChunk]
    citations: list[CitationDto]
    context_text: str
    # filled by build_prompt
    system_prompt: str
    user_prompt: str
    # filled by generate_answer
    response: str
