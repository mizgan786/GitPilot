from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user, get_container, get_db, verify_origin
from app.core.container import Container
from app.models import User
from app.schemas.chat import (
    ChatMessageRequest,
    ChatMessageResponse,
    ChatSessionResponse,
    CreateChatSessionRequest,
)
from app.utils.sse import SSE_HEADERS

router = APIRouter(prefix="/api/chat", tags=["chat"], dependencies=[Depends(verify_origin)])


@router.post("/sessions", response_model=ChatSessionResponse)
async def create_session(
    request: CreateChatSessionRequest,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> ChatSessionResponse:
    session = await container.chat.create_session(db, user.id, request)
    return ChatSessionResponse.model_validate(session)


@router.get("/sessions", response_model=list[ChatSessionResponse])
async def list_sessions(
    repository_id: uuid.UUID = Query(alias="repositoryId"),
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> list[ChatSessionResponse]:
    sessions = await container.chat.list_sessions(db, user.id, repository_id)
    return [ChatSessionResponse.model_validate(s) for s in sessions]


@router.get("/sessions/{session_id}", response_model=list[ChatMessageResponse])
async def get_messages(
    session_id: uuid.UUID,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> list[ChatMessageResponse]:
    messages = await container.chat.get_messages(db, user.id, session_id)
    return [ChatMessageResponse.model_validate(m) for m in messages]


@router.post("/sessions/{session_id}/messages")
async def send_message(
    session_id: uuid.UUID,
    request: ChatMessageRequest,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
) -> StreamingResponse:
    """Streams the answer as Server-Sent Events (see ``app/utils/sse.py``)."""
    # Ownership / READY checks happen first so failures are ordinary JSON errors.
    await container.chat.ensure_chat_ready(user.id, session_id)
    return StreamingResponse(
        container.chat.stream_reply(user.id, session_id, request.content),
        media_type="text/event-stream",
        headers=SSE_HEADERS,
    )
