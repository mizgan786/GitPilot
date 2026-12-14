from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

import anyio
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agents.deps import ChatGraphDeps
from app.agents.nodes import message_to_payload
from app.core.errors import BadRequestError, NotFoundError
from app.models import ChatMessage, ChatSession, IndexStatus, MessageRole, Repository
from app.schemas.chat import ChatMessageResponse, CreateChatSessionRequest
from app.services.rag.citations import citations_to_json
from app.utils.sse import format_sse
from app.utils.text import safe_error_message

logger = logging.getLogger(__name__)


class ChatService:
    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        graph: CompiledStateGraph,
        graph_deps: ChatGraphDeps,
        stream_timeout_seconds: float,
    ) -> None:
        self._sf = session_factory
        self._graph = graph
        self._deps = graph_deps
        self._timeout = stream_timeout_seconds

    # ---------------------------------------------------------------- sessions
    async def create_session(
        self, db: AsyncSession, user_id: uuid.UUID, request: CreateChatSessionRequest
    ) -> ChatSession:
        repo = (
            await db.execute(
                select(Repository).where(
                    Repository.id == request.repository_id, Repository.user_id == user_id
                )
            )
        ).scalar_one_or_none()
        if repo is None:
            raise NotFoundError("Repository not found")
        if repo.index_status != IndexStatus.READY:
            raise BadRequestError("Repository must be indexed before chatting")

        title = request.title.strip() if request.title and request.title.strip() else None
        session = ChatSession(
            user_id=user_id, repository_id=repo.id, title=title or f"Chat with {repo.full_name}"
        )
        db.add(session)
        await db.flush()
        return session

    async def list_sessions(
        self, db: AsyncSession, user_id: uuid.UUID, repository_id: uuid.UUID
    ) -> list[ChatSession]:
        owned = (
            await db.execute(
                select(Repository.id).where(Repository.id == repository_id, Repository.user_id == user_id)
            )
        ).scalar_one_or_none()
        if owned is None:
            raise NotFoundError("Repository not found")
        stmt = (
            select(ChatSession)
            .where(ChatSession.user_id == user_id, ChatSession.repository_id == repository_id)
            .order_by(ChatSession.created_at.desc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def get_messages(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> list[ChatMessage]:
        await self._require_session(db, user_id, session_id)
        stmt = (
            select(ChatMessage)
            .where(ChatMessage.session_id == session_id)
            .order_by(ChatMessage.created_at.asc(), ChatMessage.id.asc())
        )
        return list((await db.execute(stmt)).scalars().all())

    async def _require_session(
        self, db: AsyncSession, user_id: uuid.UUID, session_id: uuid.UUID
    ) -> ChatSession:
        session = (
            await db.execute(
                select(ChatSession).where(ChatSession.id == session_id, ChatSession.user_id == user_id)
            )
        ).scalar_one_or_none()
        if session is None:
            raise NotFoundError("Chat session not found")
        return session

    async def ensure_chat_ready(self, user_id: uuid.UUID, session_id: uuid.UUID) -> None:
        """Fail with a normal HTTP error *before* the event stream starts."""
        async with self._sf() as db:
            session = await self._require_session(db, user_id, session_id)
            repo = (
                await db.execute(
                    select(Repository).where(
                        Repository.id == session.repository_id, Repository.user_id == user_id
                    )
                )
            ).scalar_one_or_none()
            if repo is None:
                raise NotFoundError("Repository not found")
            if repo.index_status != IndexStatus.READY:
                raise BadRequestError("Repository is not ready for chat")

    # --------------------------------------------------------------- streaming
    async def stream_reply(
        self, user_id: uuid.UUID, session_id: uuid.UUID, content: str
    ) -> AsyncIterator[str]:
        """Run the chat graph and yield SSE frames.

        Event order: ``user_message`` -> ``token``* -> ``assistant_message`` -> ``done``.
        """
        initial: dict[str, Any] = {"user_id": user_id, "session_id": session_id, "question": content.strip()}
        config = {"configurable": {"deps": self._deps}}
        tokens: list[str] = []
        final: dict[str, Any] = {}

        try:
            async with asyncio.timeout(self._timeout):
                async for mode, payload in self._graph.astream(
                    initial, config=config, stream_mode=["custom", "updates"]
                ):
                    if mode == "custom":
                        if payload["event"] == "token":
                            tokens.append(payload["data"])
                        yield format_sse(payload["event"], payload["data"])
                    else:  # "updates": {node_name: partial_state}
                        for update in payload.values():
                            final.update(update or {})

            answer = final.get("response") or "".join(tokens)
            assistant = await self._save_assistant(session_id, answer, final.get("citations", []))
            yield format_sse("assistant_message", message_to_payload(assistant))
            yield format_sse("done", "[DONE]")

        except (asyncio.CancelledError, GeneratorExit):
            # The browser went away (Stop button / tab closed). Keep what was generated so
            # the conversation history stays coherent, then let the cancellation proceed.
            partial = "".join(tokens)
            if partial.strip():
                with anyio.CancelScope(shield=True):
                    try:
                        await self._save_assistant(session_id, partial, final.get("citations", []))
                    except Exception:  # noqa: BLE001
                        logger.exception("Could not save partial answer for session %s", session_id)
            raise
        except Exception as exc:
            logger.error("Chat stream failed for session %s: %s", session_id, safe_error_message(exc))
            logger.debug("Chat stream failure details", exc_info=True)
            # Extra event for API clients that understand it; the bundled frontend ignores
            # unknown events and surfaces the aborted connection as a toast.
            yield format_sse("error", {"message": safe_error_message(exc)})
            raise

    async def _save_assistant(
        self, session_id: uuid.UUID, answer: str, citations: list[Any]
    ) -> ChatMessage:
        async with self._sf() as db:
            message = ChatMessage(
                session_id=session_id,
                role=MessageRole.ASSISTANT,
                content=answer,
                citations=citations_to_json(citations),
            )
            db.add(message)
            await db.commit()
            return message


def message_response(message: ChatMessage) -> ChatMessageResponse:
    return ChatMessageResponse.model_validate(message)
