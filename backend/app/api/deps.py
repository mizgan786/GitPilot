from __future__ import annotations

from collections.abc import AsyncIterator

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.container import Container
from app.core.errors import ForbiddenError, UnauthorizedError
from app.models import User

_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def get_container(request: Request) -> Container:
    return request.app.state.container


async def get_db(container: Container = Depends(get_container)) -> AsyncIterator[AsyncSession]:
    """One transaction per request: commit on success, roll back on any error."""
    async with container.session_factory() as session:
        try:
            yield session
            await session.commit()
        except BaseException:
            await session.rollback()
            raise


async def current_user(
    request: Request,
    container: Container = Depends(get_container),
) -> User:
    """Resolve the logged-in user from the session cookie.

    Uses its own short-lived DB session (closed before the handler runs) so that a
    long-lived SSE response never keeps a pooled connection checked out.
    """
    token = request.cookies.get(container.settings.session_cookie_name)
    async with container.session_factory() as session:
        user = await container.users.user_for_session_token(session, token)
    if user is None:
        raise UnauthorizedError("Not authenticated")
    return user


async def verify_origin(request: Request, container: Container = Depends(get_container)) -> None:
    """CSRF defence in depth on top of SameSite cookies: reject state-changing browser
    requests whose ``Origin`` is not one of our own. Non-browser clients send no Origin."""
    if request.method not in _UNSAFE_METHODS:
        return
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in container.settings.trusted_origins:
        raise ForbiddenError("Cross-origin request rejected")
