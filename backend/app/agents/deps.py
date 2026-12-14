from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from langchain_core.language_models.chat_models import BaseChatModel
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.services.rag.retriever import CodeContextRetriever


@dataclass(frozen=True)
class ChatGraphDeps:
    """Runtime dependencies injected into graph nodes via ``config["configurable"]["deps"]``."""

    session_factory: async_sessionmaker[AsyncSession]
    retriever: CodeContextRetriever
    chat_model_factory: Callable[[], BaseChatModel]
