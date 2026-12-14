from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import current_user, get_container, get_db, verify_origin
from app.core.container import Container
from app.core.errors import AppError, ServiceUnavailableError
from app.core.security import (
    OAUTH_STATE_COOKIE,
    OAUTH_STATE_MAX_AGE_SECONDS,
    new_oauth_state,
    sign_oauth_state,
    verify_oauth_state,
)
from app.models import User
from app.schemas.user import LoginUrlResponse, UserResponse

logger = logging.getLogger(__name__)

# OAuth browser-redirect endpoints (outside /api, same paths the Spring backend exposed).
oauth_router = APIRouter(tags=["oauth"])
# JSON API.
api_router = APIRouter(prefix="/api/auth", tags=["auth"], dependencies=[Depends(verify_origin)])

GITHUB_LOGIN_PATH = "/oauth2/authorization/github"


def _cookie_kwargs(container: Container) -> dict:
    s = container.settings
    return {"httponly": True, "secure": s.cookie_secure, "samesite": s.cookie_samesite, "path": "/"}


@oauth_router.get(GITHUB_LOGIN_PATH)
async def start_github_login(container: Container = Depends(get_container)) -> RedirectResponse:
    s = container.settings
    if not s.github_client_id or not s.github_client_secret:
        raise ServiceUnavailableError(
            "GitHub OAuth is not configured. Set GITHUB_CLIENT_ID and GITHUB_CLIENT_SECRET."
        )
    state = new_oauth_state()
    url = container.github.authorization_url(
        redirect_uri=s.github_redirect_uri, state=state, scope=s.github_scopes
    )
    response = RedirectResponse(url, status_code=302)
    response.set_cookie(
        OAUTH_STATE_COOKIE,
        sign_oauth_state(s.secret_key.get_secret_value(), state),
        max_age=OAUTH_STATE_MAX_AGE_SECONDS,
        **_cookie_kwargs(container),
    )
    return response


@oauth_router.get("/login/oauth2/code/github")
async def github_callback(
    request: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> RedirectResponse:
    s = container.settings
    failure_url = f"{s.frontend_url}/login?error=oauth_failed"

    def fail(reason: str) -> RedirectResponse:
        logger.warning("GitHub login failed: %s", reason)
        response = RedirectResponse(failure_url, status_code=302)
        response.delete_cookie(OAUTH_STATE_COOKIE, path="/")
        return response

    if error or not code:
        return fail(f"GitHub returned error={error!r}")
    if not verify_oauth_state(
        s.secret_key.get_secret_value(), request.cookies.get(OAUTH_STATE_COOKIE), state
    ):
        return fail("invalid or expired OAuth state")

    try:
        access_token, scopes = await container.github.exchange_code(code, s.github_redirect_uri)
        profile = await container.github.get_authenticated_user(access_token)
        user = await container.users.upsert_from_github(db, profile, access_token, scopes)
        session_token, _ = await container.users.create_session(db, user.id)
        await db.commit()  # persist before redirecting: the next request needs the session
    except AppError as exc:
        return fail(exc.message)
    except Exception:  # noqa: BLE001
        logger.exception("Unexpected error during GitHub login")
        return fail("unexpected error")

    response = RedirectResponse(f"{s.frontend_url}/auth/callback", status_code=302)
    response.set_cookie(
        s.session_cookie_name, session_token, max_age=s.session_max_age_seconds, **_cookie_kwargs(container)
    )
    response.delete_cookie(OAUTH_STATE_COOKIE, path="/")
    return response


@api_router.get("/login-url", response_model=LoginUrlResponse)
async def login_url() -> LoginUrlResponse:
    return LoginUrlResponse(url=GITHUB_LOGIN_PATH)


@api_router.get("/me", response_model=UserResponse)
async def me(user: User = Depends(current_user)) -> UserResponse:
    return UserResponse.model_validate(user)


@api_router.post("/logout", status_code=204)
async def logout(
    request: Request,
    container: Container = Depends(get_container),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """Invalidate the server-side session and clear the cookie. Idempotent."""
    s = container.settings
    await container.users.delete_session(db, request.cookies.get(s.session_cookie_name))
    response = Response(status_code=204)
    response.delete_cookie(
        s.session_cookie_name, path="/", secure=s.cookie_secure, httponly=True, samesite=s.cookie_samesite
    )
    return response
