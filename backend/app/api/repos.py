from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user, get_container, get_db, verify_origin
from app.core.container import Container
from app.models import User
from app.schemas.repository import IndexStatusResponse, RepositoryResponse

router = APIRouter(prefix="/api/repos", tags=["repositories"], dependencies=[Depends(verify_origin)])


@router.get("", response_model=list[RepositoryResponse])
async def list_repositories(
    refresh: bool = True,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> list[RepositoryResponse]:
    repos = (
        await container.repos.sync_and_list(db, user)
        if refresh
        else await container.repos.list_stored(db, user.id)
    )
    return [container.repos.to_response(r) for r in repos]


@router.get("/{repo_id}", response_model=RepositoryResponse)
async def get_repository(
    repo_id: uuid.UUID,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> RepositoryResponse:
    repo = await container.repos.require_owned(db, repo_id, user.id)
    return container.repos.to_response(repo)


@router.post("/{repo_id}/index", response_model=RepositoryResponse, status_code=202)
async def start_indexing(
    repo_id: uuid.UUID,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> JSONResponse:
    """Flip to INDEXING, kick off the background job, return immediately (202).

    Works for first-time indexing, re-indexing, and retrying a FAILED run.
    """
    repo = await container.repos.require_owned(db, repo_id, user.id)
    updated = await container.indexing.start(db, repo.id, user.id)
    # The status change must be visible (committed) before the job starts reading it.
    body = container.repos.to_response(updated).model_dump(mode="json", by_alias=True)
    await db.commit()
    container.indexing.launch(updated.id, user.id)
    return JSONResponse(body, status_code=202)


@router.get("/{repo_id}/status", response_model=IndexStatusResponse)
async def indexing_status(
    repo_id: uuid.UUID,
    user: User = Depends(current_user),
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> IndexStatusResponse:
    repo = await container.repos.require_owned(db, repo_id, user.id)
    return container.repos.to_status(repo)
