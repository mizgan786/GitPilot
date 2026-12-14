import uuid
from datetime import datetime

from pydantic import Field, field_validator

from app.models.enums import MessageRole
from app.schemas.base import CamelModel

MAX_MESSAGE_CHARS = 8000
MAX_TITLE_CHARS = 200


class CitationDto(CamelModel):
    file_path: str
    start_line: int | None = None
    end_line: int | None = None
    language: str | None = None


class CreateChatSessionRequest(CamelModel):
    repository_id: uuid.UUID
    title: str | None = Field(default=None, max_length=MAX_TITLE_CHARS)


class ChatMessageRequest(CamelModel):
    content: str = Field(max_length=MAX_MESSAGE_CHARS)

    @field_validator("content")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class ChatSessionResponse(CamelModel):
    id: uuid.UUID
    repository_id: uuid.UUID
    title: str
    created_at: datetime


class ChatMessageResponse(CamelModel):
    id: uuid.UUID
    role: MessageRole
    content: str
    citations: list[CitationDto] = Field(default_factory=list)
    created_at: datetime
