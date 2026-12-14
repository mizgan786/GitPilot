"""Nodes of the chat graph. Each takes the state and returns a partial state update.

Nodes that talk to the client emit *custom stream events* (``get_stream_writer``); the
chat service turns those into SSE frames. That is how tokens reach the browser while
the graph is still running.
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from sqlalchemy import select

from app.agents.deps import ChatGraphDeps
from app.agents.state import ChatState
from app.core.errors import BadGatewayError, BadRequestError, NotFoundError
from app.models import ChatMessage, ChatSession, IndexStatus, MessageRole, Repository
from app.schemas.chat import ChatMessageResponse
from app.services.rag import prompts

logger = logging.getLogger(__name__)


def _deps(config: RunnableConfig) -> ChatGraphDeps:
    return config["configurable"]["deps"]


def message_to_payload(message: ChatMessage) -> dict[str, Any]:
    return ChatMessageResponse.model_validate(message).model_dump(mode="json", by_alias=True)


async def validate_session(state: ChatState, config: RunnableConfig) -> dict[str, Any]:
    """Check session + repository ownership and READY status, then persist the user's message."""
    deps = _deps(config)
    async with deps.session_factory() as db:
        chat_session = (
            await db.execute(
                select(ChatSession).where(
                    ChatSession.id == state["session_id"], ChatSession.user_id == state["user_id"]
                )
            )
        ).scalar_one_or_none()
        if chat_session is None:
            raise NotFoundError("Chat session not found")

        repo = (
            await db.execute(
                select(Repository).where(
                    Repository.id == chat_session.repository_id,
                    Repository.user_id == state["user_id"],
                )
            )
        ).scalar_one_or_none()
        if repo is None:
            raise NotFoundError("Repository not found")
        if repo.index_status != IndexStatus.READY:
            raise BadRequestError("Repository is not ready for chat")

        user_message = ChatMessage(
            session_id=chat_session.id, role=MessageRole.USER, content=state["question"], citations=[]
        )
        db.add(user_message)
        await db.commit()
        payload = message_to_payload(user_message)
        update = {
            "repository_id": repo.id,
            "repository_full_name": repo.full_name,
            "user_message": payload,
        }

    get_stream_writer()({"event": "user_message", "data": payload})
    return update


async def retrieve_context(state: ChatState, config: RunnableConfig) -> dict[str, Any]:
    """Top-k semantic search in pgvector, restricted to this user's repository."""
    context = await _deps(config).retriever.retrieve(
        repository_id=state["repository_id"], user_id=state["user_id"], question=state["question"]
    )
    return {
        "documents": context.chunks,
        "citations": context.citations,
        "context_text": context.context_text,
    }


async def build_prompt(state: ChatState, config: RunnableConfig) -> dict[str, Any]:
    return {
        "system_prompt": prompts.system_prompt(state["repository_full_name"]),
        "user_prompt": prompts.user_prompt(state["context_text"], state["question"]),
    }


def _text_of(chunk: Any) -> str:
    """Plain text of a streamed message chunk (content may be a str or a list of blocks)."""
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content or []:
        if isinstance(block, str):
            parts.append(block)
        elif isinstance(block, dict) and block.get("type") in (None, "text"):
            parts.append(str(block.get("text", "")))
    return "".join(parts)


async def generate_answer(state: ChatState, config: RunnableConfig) -> dict[str, Any]:
    """Stream the model's answer token by token."""
    model = _deps(config).chat_model_factory()
    write = get_stream_writer()
    parts: list[str] = []
    messages = [SystemMessage(content=state["system_prompt"]), HumanMessage(content=state["user_prompt"])]
    async for chunk in model.astream(messages):
        token = _text_of(chunk)
        if token:
            parts.append(token)
            write({"event": "token", "data": token})
    answer = "".join(parts)
    if not answer.strip():
        raise BadGatewayError("The model returned an empty response")
    return {"response": answer}
