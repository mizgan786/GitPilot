from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import NotFoundError
from app.models import Repository, User
from app.schemas.repository import IndexStatusResponse, RepositoryResponse
from app.services.github.client import GitHubClient
from app.services.user_service import UserService
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

_UPSERT_BATCH = 200


class RepoService:
    def __init__(self, github: GitHubClient, users: UserService) -> None:
        self._github = github
        self._users = users

    async def sync_and_list(self, session: AsyncSession, user: User) -> list[Repository]:
        """Pull the user's repositories from GitHub and upsert them (no duplicates)."""
        token = self._users.decrypt_access_token(user)
        remote_repos = await self._github.list_user_repos(token)

        rows = [self._row_from_remote(user.id, remote) for remote in remote_repos]
        # GitHub can return the same repo twice when affiliations overlap.
        unique = {row["github_repo_id"]: row for row in rows}

        saved: list[Repository] = []
        values_list = list(unique.values())
        for i in range(0, len(values_list), _UPSERT_BATCH):
            batch = values_list[i : i + _UPSERT_BATCH]
            stmt = pg_insert(Repository).values(batch)
            stmt = stmt.on_conflict_do_update(
                constraint="uq_repositories_user_repo",
                # Metadata only: indexing state/progress is never touched by a sync.
                set_={
                    "owner": stmt.excluded.owner,
                    "name": stmt.excluded.name,
                    "full_name": stmt.excluded.full_name,
                    "is_private": stmt.excluded.is_private,
                    "default_branch": stmt.excluded.default_branch,
                    "language": stmt.excluded.language,
                    "html_url": stmt.excluded.html_url,
                    "description": stmt.excluded.description,
                    "updated_at": utcnow(),
                },
            ).returning(Repository)
            result = await session.execute(stmt.execution_options(populate_existing=True))
            saved.extend(result.scalars().all())

        saved.sort(key=lambda r: r.full_name.lower())
        return saved

    async def list_stored(self, session: AsyncSession, user_id: uuid.UUID) -> list[Repository]:
        stmt = (
            select(Repository)
            .where(Repository.user_id == user_id)
            .order_by(func.lower(Repository.full_name))
        )
        return list((await session.execute(stmt)).scalars().all())

    async def require_owned(
        self, session: AsyncSession, repo_id: uuid.UUID, user_id: uuid.UUID
    ) -> Repository:
        """Ownership is enforced in the query: another user's repo is indistinguishable from a missing one."""
        stmt = select(Repository).where(Repository.id == repo_id, Repository.user_id == user_id)
        repo = (await session.execute(stmt)).scalar_one_or_none()
        if repo is None:
            raise NotFoundError("Repository not found")
        return repo

    @staticmethod
    def to_response(repo: Repository) -> RepositoryResponse:
        return RepositoryResponse.model_validate(repo)

    @staticmethod
    def to_status(repo: Repository) -> IndexStatusResponse:
        return IndexStatusResponse(
            repository_id=repo.id,
            index_status=repo.index_status,
            files_total=repo.files_total,
            files_processed=repo.files_processed,
            chunk_count=repo.chunk_count,
            indexed_at=repo.indexed_at,
            error_message=repo.error_message,
        )

    @staticmethod
    def _row_from_remote(user_id: uuid.UUID, remote: dict[str, Any]) -> dict[str, Any]:
        full_name = str(remote["full_name"])
        owner, _, name = full_name.partition("/")
        if not name:  # defensive: unexpected payload shape
            owner = str((remote.get("owner") or {}).get("login") or "")
            name = str(remote.get("name") or full_name)
        now = utcnow()
        return {
            "id": uuid.uuid4(),
            "user_id": user_id,
            "github_repo_id": int(remote["id"]),
            "owner": owner,
            "name": name,
            "full_name": full_name,
            "is_private": bool(remote.get("private")),
            "default_branch": remote.get("default_branch") or "main",
            "language": remote.get("language"),
            "html_url": remote.get("html_url"),
            "description": remote.get("description"),
            "created_at": now,
            "updated_at": now,
        }
