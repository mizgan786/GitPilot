"""GitHub OAuth + REST API client (async, httpx)."""

from __future__ import annotations

import asyncio
import base64
import logging
from typing import Any
from urllib.parse import quote

import httpx

from app.core.errors import AppError

logger = logging.getLogger(__name__)

OAUTH_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
OAUTH_TOKEN_URL = "https://github.com/login/oauth/access_token"
_PER_PAGE = 100
_MAX_RETRY_WAIT_SECONDS = 30.0


class GitHubError(AppError):
    """Generic GitHub API failure (surfaces as 502)."""

    status_code = 502


class GitHubAuthError(GitHubError):
    """The stored GitHub token was rejected (revoked / expired) -> client must re-login."""

    status_code = 401


class GitHubNotFoundError(GitHubError):
    status_code = 404


class GitHubRateLimitError(GitHubError):
    status_code = 429


class GitHubClient:
    def __init__(
        self,
        *,
        base_url: str = "https://api.github.com",
        client_id: str | None = None,
        client_secret: str | None = None,
        max_repo_pages: int = 10,
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 30.0,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._max_repo_pages = max_repo_pages
        self._max_retries = max(1, max_retries)
        self._retry_base_delay = retry_base_delay
        self._http = httpx.AsyncClient(
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "GitPilot",
            },
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------------ OAuth
    def authorization_url(self, *, redirect_uri: str, state: str, scope: str) -> str:
        if not self._client_id:
            raise GitHubError("GitHub OAuth is not configured (GITHUB_CLIENT_ID is missing)")
        from urllib.parse import urlencode

        query = urlencode(
            {
                "client_id": self._client_id,
                "redirect_uri": redirect_uri,
                "scope": scope,
                "state": state,
                "allow_signup": "true",
            }
        )
        return f"{OAUTH_AUTHORIZE_URL}?{query}"

    async def exchange_code(self, code: str, redirect_uri: str) -> tuple[str, str]:
        """Exchange an authorization code for ``(access_token, granted_scopes)``."""
        if not self._client_id or not self._client_secret:
            raise GitHubError("GitHub OAuth is not configured")
        try:
            resp = await self._http.post(
                OAUTH_TOKEN_URL,
                data={
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                    "code": code,
                    "redirect_uri": redirect_uri,
                },
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise GitHubError(f"Could not reach GitHub: {exc.__class__.__name__}") from exc
        if resp.status_code != 200:
            raise GitHubError(f"GitHub token exchange failed with HTTP {resp.status_code}")
        payload = resp.json()
        token = payload.get("access_token")
        if not token:
            description = payload.get("error_description") or payload.get("error") or "unknown error"
            raise GitHubAuthError(f"GitHub rejected the authorization code: {description}")
        return token, payload.get("scope", "") or ""

    # --------------------------------------------------------------- REST API
    async def get_authenticated_user(self, token: str) -> dict[str, Any]:
        resp = await self._request("GET", "/user", token)
        return resp.json()

    async def list_user_repos(self, token: str) -> list[dict[str, Any]]:
        """All repos the user owns, collaborates on, or can see via organisations (paginated)."""
        repos: list[dict[str, Any]] = []
        for page in range(1, self._max_repo_pages + 1):
            resp = await self._request(
                "GET",
                "/user/repos",
                token,
                params={
                    "affiliation": "owner,collaborator,organization_member",
                    "sort": "updated",
                    "per_page": _PER_PAGE,
                    "page": page,
                },
            )
            batch = resp.json()
            if not batch:
                break
            repos.extend(batch)
            if len(batch) < _PER_PAGE:
                break
        else:
            logger.warning("Stopped listing repositories after %s pages", self._max_repo_pages)
        return repos

    async def get_repo_tree(self, token: str, owner: str, repo: str, branch: str) -> dict[str, Any]:
        path = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/git/trees/{quote(branch, safe='')}"
        resp = await self._request("GET", path, token, params={"recursive": "1"})
        return resp.json()

    async def get_file_content(self, token: str, owner: str, repo: str, path: str, ref: str | None = None) -> str | None:
        """Decoded UTF-8 text of a file, or ``None`` if GitHub returns no inline content."""
        url = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}/contents/{quote(path, safe='/')}"
        resp = await self._request("GET", url, token, params={"ref": ref} if ref else None)
        body = resp.json()
        if not isinstance(body, dict):  # a directory listing
            return None
        content = body.get("content")
        if content is None:
            return None
        if body.get("encoding") == "base64":
            raw = base64.b64decode("".join(str(content).split()))
            return raw.decode("utf-8", errors="replace")
        return str(content)

    # ---------------------------------------------------------------- internals
    async def _request(
        self, method: str, url: str, token: str, *, params: dict[str, Any] | None = None
    ) -> httpx.Response:
        last_error: GitHubError | None = None
        for attempt in range(1, self._max_retries + 1):
            try:
                resp = await self._http.request(
                    method, url, params=params, headers={"Authorization": f"Bearer {token}"}
                )
            except httpx.HTTPError as exc:
                last_error = GitHubError(f"Could not reach GitHub: {exc.__class__.__name__}")
                logger.warning("GitHub request failed (attempt %s): %s", attempt, exc)
                if attempt < self._max_retries:
                    await asyncio.sleep(self._retry_base_delay * 2 ** (attempt - 1))
                    continue
                raise last_error from exc

            if resp.status_code < 400:
                return resp

            error = self._error_for(resp)
            wait = self._retry_wait(resp, attempt)
            retryable = isinstance(error, GitHubRateLimitError) or resp.status_code >= 500
            if retryable and attempt < self._max_retries and wait is not None:
                logger.warning("GitHub %s on %s; retrying in %.1fs", resp.status_code, url, wait)
                await asyncio.sleep(wait)
                last_error = error
                continue
            raise error
        raise last_error or GitHubError("GitHub request failed")

    def _retry_wait(self, resp: httpx.Response, attempt: int) -> float | None:
        retry_after = resp.headers.get("retry-after")
        if retry_after and retry_after.isdigit():
            seconds = float(retry_after)
            return seconds if seconds <= _MAX_RETRY_WAIT_SECONDS else None
        if resp.headers.get("x-ratelimit-remaining") == "0":
            reset = resp.headers.get("x-ratelimit-reset")
            if reset and reset.isdigit():
                import time

                seconds = float(reset) - time.time()
                return max(seconds, 0.0) if seconds <= _MAX_RETRY_WAIT_SECONDS else None
            return None
        return self._retry_base_delay * 2 ** (attempt - 1)

    @staticmethod
    def _error_for(resp: httpx.Response) -> GitHubError:
        try:
            message = resp.json().get("message", "")
        except ValueError:
            message = ""
        status = resp.status_code
        if status == 401:
            return GitHubAuthError("GitHub rejected the access token. Please sign in again.")
        if status == 404:
            return GitHubNotFoundError(f"GitHub resource not found: {message}".strip())
        if status == 429 or (status == 403 and (
            resp.headers.get("x-ratelimit-remaining") == "0"
            or "rate limit" in message.lower()
            or resp.headers.get("retry-after")
        )):
            return GitHubRateLimitError("GitHub API rate limit reached. Try again later.")
        if status == 409:
            return GitHubError(f"GitHub could not read the repository ({message or 'conflict'})")
        return GitHubError(f"GitHub API error {status}: {message}".strip())
