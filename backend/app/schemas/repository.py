import uuid
from datetime import datetime

from app.models.enums import IndexStatus
from app.schemas.base import CamelModel


class RepositoryResponse(CamelModel):
    id: uuid.UUID
    github_repo_id: int
    owner: str
    name: str
    full_name: str
    is_private: bool
    default_branch: str
    language: str | None = None
    html_url: str | None = None
    description: str | None = None
    index_status: IndexStatus
    indexed_at: datetime | None = None
    chunk_count: int
    files_total: int
    files_processed: int
    error_message: str | None = None


class IndexStatusResponse(CamelModel):
    repository_id: uuid.UUID
    index_status: IndexStatus
    files_total: int
    files_processed: int
    chunk_count: int
    indexed_at: datetime | None = None
    error_message: str | None = None
