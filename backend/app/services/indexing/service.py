"""Repository indexing pipeline.

GitHub tree -> filter -> fetch files -> chunk (with line numbers) -> embed (OpenAI)
-> store in pgvector, with progress written to the ``repositories`` row as it goes.

Indexing runs as an asyncio background task: ``POST /index`` flips the repository to
``INDEXING`` atomically, launches the task and returns immediately.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from langchain_core.embeddings import Embeddings
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import Settings
from app.core.encryption import TokenCipher, TokenDecryptionError
from app.core.errors import AppError, BadRequestError, NotFoundError
from app.models import IndexStatus, Repository, User
from app.services.github.client import GitHubAuthError, GitHubClient, GitHubRateLimitError
from app.services.indexing.chunker import ChunkData, chunk_text
from app.services.indexing.file_filter import detect_language, is_eligible
from app.services.rag.vector_store import PgVectorStore
from app.utils.text import safe_error_message
from app.utils.time import utcnow

logger = logging.getLogger(__name__)

# Errors that make every further request pointless: abort the whole run.
_FATAL_FETCH_ERRORS = (GitHubAuthError, GitHubRateLimitError)


class IndexingError(AppError):
    status_code = 500


class IndexingService:
    def __init__(
        self,
        *,
        settings: Settings,
        session_factory: async_sessionmaker[AsyncSession],
        github: GitHubClient,
        cipher: TokenCipher,
        embeddings: Embeddings,
        vector_store: PgVectorStore,
    ) -> None:
        self._settings = settings
        self._sf = session_factory
        self._github = github
        self._cipher = cipher
        self._embeddings = embeddings
        self._store = vector_store
        self._tasks: set[asyncio.Task[None]] = set()

    # ------------------------------------------------------------- start / launch
    async def start(self, session: AsyncSession, repo_id: uuid.UUID, user_id: uuid.UUID) -> Repository:
        """Atomically move a repository to INDEXING (compare-and-set, safe under concurrent calls)."""
        stmt = (
            update(Repository)
            .where(
                Repository.id == repo_id,
                Repository.user_id == user_id,
                Repository.index_status != IndexStatus.INDEXING,
            )
            .values(
                index_status=IndexStatus.INDEXING,
                files_total=0,
                files_processed=0,
                chunk_count=0,
                error_message=None,
                updated_at=utcnow(),
            )
            .returning(Repository)
            .execution_options(populate_existing=True)
        )
        repo = (await session.execute(stmt)).scalar_one_or_none()
        if repo is not None:
            return repo

        exists = (
            await session.execute(
                select(Repository.id).where(Repository.id == repo_id, Repository.user_id == user_id)
            )
        ).scalar_one_or_none()
        if exists is None:
            raise NotFoundError("Repository not found")
        raise BadRequestError("Repository is already being indexed")

    def launch(self, repo_id: uuid.UUID, user_id: uuid.UUID) -> asyncio.Task[None]:
        """Run indexing in the background. A strong reference is kept until the task ends."""
        task = asyncio.create_task(self.run(repo_id, user_id), name=f"index-{repo_id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def shutdown(self) -> None:
        """Cancel running jobs (each marks its repository FAILED so it can be retried)."""
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def recover_interrupted(self) -> int:
        """Repos left INDEXING by a crash/restart can never finish: mark them FAILED (retryable)."""
        async with self._sf() as session:
            result = await session.execute(
                update(Repository)
                .where(Repository.index_status == IndexStatus.INDEXING)
                .values(
                    index_status=IndexStatus.FAILED,
                    error_message="Indexing was interrupted by a server restart. Please retry.",
                    updated_at=utcnow(),
                )
            )
            await session.commit()
            count = result.rowcount or 0
        if count:
            logger.warning("Marked %s interrupted indexing job(s) as FAILED", count)
        return count

    # --------------------------------------------------------------------- run
    async def run(self, repo_id: uuid.UUID, user_id: uuid.UUID) -> None:
        try:
            await self._index(repo_id, user_id)
        except asyncio.CancelledError:
            logger.warning("Indexing of %s cancelled", repo_id)
            await asyncio.shield(
                self._fail(repo_id, "Indexing was interrupted because the server is shutting down. Please retry.")
            )
            raise
        except Exception as exc:
            logger.exception("Indexing failed for repository %s", repo_id)
            await self._fail(repo_id, safe_error_message(exc))

    async def _index(self, repo_id: uuid.UUID, user_id: uuid.UUID) -> None:
        s = self._settings
        async with self._sf() as session:
            repo = await session.get(Repository, repo_id)
            if repo is None or repo.user_id != user_id:
                raise NotFoundError("Repository not found")
            user = await session.get(User, user_id)
            if user is None:
                raise NotFoundError("User not found")
            try:
                token = self._cipher.decrypt(user.access_token)
            except TokenDecryptionError as exc:
                raise IndexingError(str(exc)) from exc
            owner, name, branch, full_name = repo.owner, repo.name, repo.default_branch, repo.full_name
            # Never leave duplicate embeddings behind from a previous run.
            await self._store.delete_repository(session, repo_id)
            await session.commit()

        tree = await self._github.get_repo_tree(token, owner, name, branch)
        if tree.get("truncated"):
            logger.warning("GitHub truncated the file tree of %s; some files are not indexed", full_name)
        paths = self._eligible_paths(tree)
        if not paths:
            raise IndexingError("No indexable source files were found in this repository.")

        total = len(paths)
        await self._report(repo_id, total=total, processed=0, chunks=0)
        logger.info("Indexing %s: %s eligible files", full_name, total)

        pending: list[ChunkData] = []
        processed = stored = failed = reported = 0
        concurrency = max(1, s.github_fetch_concurrency)

        for i in range(0, total, concurrency):
            batch_paths = paths[i : i + concurrency]
            results = await asyncio.gather(
                *(self._fetch_and_chunk(token, owner, name, branch, p) for p in batch_paths),
                return_exceptions=True,
            )
            for path, result in zip(batch_paths, results, strict=True):
                if isinstance(result, _FATAL_FETCH_ERRORS):
                    raise result
                if isinstance(result, asyncio.CancelledError):
                    raise result
                if isinstance(result, BaseException):
                    failed += 1
                    logger.warning("Skipping %s in %s: %s", path, full_name, safe_error_message(result))
                else:
                    pending.extend(result)

            while len(pending) >= s.indexing_batch_size:
                stored += await self._embed_and_store(repo_id, user_id, pending[: s.indexing_batch_size])
                del pending[: s.indexing_batch_size]

            processed += len(batch_paths)
            if processed - reported >= s.indexing_progress_every_n_files or processed == total:
                await self._report(repo_id, total=total, processed=processed, chunks=stored)
                reported = processed
            if s.github_api_delay_ms > 0:
                await asyncio.sleep(s.github_api_delay_ms / 1000)

        while pending:
            take = pending[: s.indexing_batch_size]
            stored += await self._embed_and_store(repo_id, user_id, take)
            del pending[: s.indexing_batch_size]

        if failed == total:
            raise IndexingError("None of the repository's files could be read from GitHub.")
        if stored == 0:
            raise IndexingError("The repository's files produced no indexable content.")

        await self._finish(repo_id, total=total, processed=processed, chunks=stored)
        logger.info("Indexed %s: %s files, %s chunks (%s unreadable)", full_name, processed, stored, failed)

    # ---------------------------------------------------------------- pipeline
    def _eligible_paths(self, tree: dict[str, Any]) -> list[str]:
        entries = tree.get("tree") or []
        limit = self._settings.indexing_max_file_bytes
        return [
            str(e["path"])
            for e in entries
            if e.get("type") == "blob"
            and is_eligible(str(e.get("path")), int(e.get("size") or 0), limit)
        ]

    async def _fetch_and_chunk(
        self, token: str, owner: str, repo: str, branch: str, path: str
    ) -> list[ChunkData]:
        content = await self._github.get_file_content(token, owner, repo, path, ref=branch)
        return chunk_text(
            path,
            content,
            detect_language(path),
            chunk_size=self._settings.indexing_chunk_size,
            overlap=self._settings.indexing_chunk_overlap,
        )

    async def _embed_and_store(
        self, repo_id: uuid.UUID, user_id: uuid.UUID, chunks: list[ChunkData]
    ) -> int:
        vectors = await self._embeddings.aembed_documents([c.embedding_text() for c in chunks])
        async with self._sf() as session:
            count = await self._store.add_chunks(
                session, repository_id=repo_id, user_id=user_id, chunks=chunks, vectors=vectors
            )
            await session.commit()
        return count

    # ------------------------------------------------------------ status writes
    async def _report(self, repo_id: uuid.UUID, *, total: int, processed: int, chunks: int) -> None:
        async with self._sf() as session:
            await session.execute(
                update(Repository)
                .where(Repository.id == repo_id)
                .values(
                    files_total=total,
                    files_processed=processed,
                    chunk_count=chunks,
                    index_status=IndexStatus.INDEXING,
                    error_message=None,
                    updated_at=utcnow(),
                )
            )
            await session.commit()

    async def _finish(self, repo_id: uuid.UUID, *, total: int, processed: int, chunks: int) -> None:
        now = utcnow()
        async with self._sf() as session:
            await session.execute(
                update(Repository)
                .where(Repository.id == repo_id)
                .values(
                    index_status=IndexStatus.READY,
                    files_total=total,
                    files_processed=processed,
                    chunk_count=chunks,
                    indexed_at=now,
                    error_message=None,
                    updated_at=now,
                )
            )
            await session.commit()

    async def _fail(self, repo_id: uuid.UUID, message: str) -> None:
        """Mark FAILED and drop any partial vectors so a failed repo holds no stale data."""
        try:
            async with self._sf() as session:
                await self._store.delete_repository(session, repo_id)
                await session.execute(
                    update(Repository)
                    .where(Repository.id == repo_id)
                    .values(
                        index_status=IndexStatus.FAILED,
                        chunk_count=0,
                        error_message=message[:2000],
                        updated_at=utcnow(),
                    )
                )
                await session.commit()
        except Exception:  # noqa: BLE001 - last-resort path, must not raise
            logger.exception("Could not record indexing failure for repository %s", repo_id)
