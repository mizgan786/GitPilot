"""GitHub OAuth, sessions, logout and protection of authenticated endpoints."""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import parse_qs, urlparse

import pytest
from sqlalchemy import func, select, update

from app.core.security import hash_session_token
from app.models import AuthSession, User
from app.utils.time import utcnow

ME_FIELDS = {"id", "githubId", "githubUsername", "displayName", "avatarUrl"}


async def test_login_url(client):
    r = await client.get("/api/auth/login-url")
    assert r.status_code == 200
    assert r.json() == {"url": "/oauth2/authorization/github"}


async def test_authorization_redirects_to_github_with_scopes_and_state(client, env):
    r = await client.get("/oauth2/authorization/github")
    assert r.status_code == 302
    loc = urlparse(r.headers["location"])
    q = parse_qs(loc.query)
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == "https://github.com/login/oauth/authorize"
    assert q["client_id"] == ["test-client-id"]
    assert q["scope"] == ["read:user repo"]
    assert q["redirect_uri"] == ["http://localhost:3000/login/oauth2/code/github"]
    assert len(q["state"][0]) >= 16
    state_cookie = r.headers["set-cookie"]
    assert "gitpilot_oauth_state=" in state_cookie and "HttpOnly" in state_cookie


async def test_full_oauth_flow_creates_user_and_secure_session(env, client):
    code, token = env.github.add_user(42, "octocat", "The Octocat")
    start = await client.get("/oauth2/authorization/github")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

    done = await client.get("/login/oauth2/code/github", params={"code": code, "state": state})
    assert done.status_code == 302
    assert done.headers["location"] == "http://localhost:3000/auth/callback"

    set_cookies = done.headers.get_list("set-cookie")
    session_cookie = next(c for c in set_cookies if c.startswith("DEVPILOT_SESSION="))
    assert "HttpOnly" in session_cookie
    assert "SameSite=lax" in session_cookie
    assert f"Max-Age={7 * 24 * 3600}" in session_cookie
    assert "Path=/" in session_cookie

    me = await client.get("/api/auth/me")
    assert me.status_code == 200
    body = me.json()
    assert set(body) == ME_FIELDS
    assert body["githubId"] == 42 and body["githubUsername"] == "octocat"
    assert body["displayName"] == "The Octocat"
    assert body["avatarUrl"] == "https://avatars.example/42.png"
    assert token not in me.text  # the GitHub token is never exposed

    async with env.container.session_factory() as db:
        user = (await db.execute(select(User))).scalar_one()
        assert user.access_token != token  # stored encrypted
        assert env.container.cipher.decrypt(user.access_token) == token
        assert user.token_scopes == "read:user,repo"


async def test_display_name_falls_back_to_login(env, client):
    await env.login(7, "noname", None, client=client)
    assert (await client.get("/api/auth/me")).json()["displayName"] == "noname"


async def test_me_requires_authentication_json_error(client):
    r = await client.get("/api/auth/me")
    assert r.status_code == 401
    body = r.json()
    assert body["status"] == 401 and body["error"] == "Unauthorized"
    assert body["message"] == "Not authenticated" and "timestamp" in body


async def test_callback_rejects_missing_or_forged_state(env, client):
    code, _ = env.github.add_user(1, "a")
    start = await client.get("/oauth2/authorization/github")
    good_state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]

    forged = await client.get("/login/oauth2/code/github", params={"code": code, "state": "forged"})
    assert forged.status_code == 302
    assert forged.headers["location"] == "http://localhost:3000/login?error=oauth_failed"
    assert "DEVPILOT_SESSION" not in "".join(forged.headers.get_list("set-cookie"))

    # A callback with no state cookie at all (fresh browser) is rejected too.
    fresh = env.client()
    nocookie = await fresh.get("/login/oauth2/code/github", params={"code": code, "state": good_state})
    assert nocookie.headers["location"].endswith("/login?error=oauth_failed")
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_callback_handles_github_denial_and_exchange_failure(env, client):
    denied = await client.get("/login/oauth2/code/github", params={"error": "access_denied"})
    assert denied.headers["location"].endswith("/login?error=oauth_failed")

    code, _ = env.github.add_user(1, "a")
    start = await client.get("/oauth2/authorization/github")
    state = parse_qs(urlparse(start.headers["location"]).query)["state"][0]
    env.github.token_exchange_error = "bad_verification_code"
    r = await client.get("/login/oauth2/code/github", params={"code": code, "state": state})
    assert r.headers["location"].endswith("/login?error=oauth_failed")
    assert (await client.get("/api/auth/me")).status_code == 401


async def test_relogin_updates_user_instead_of_duplicating(env, client):
    await env.login(5, "old_name", "Old", client=client)
    await env.login(5, "new_name", "New", client=client)
    async with env.container.session_factory() as db:
        assert (await db.execute(select(func.count()).select_from(User))).scalar_one() == 1
        user = (await db.execute(select(User))).scalar_one()
        assert user.github_username == "new_name" and user.display_name == "New"


async def test_logout_invalidates_session_server_side(env, client):
    await env.login(1, "a", client=client)
    cookie = client.cookies.get("DEVPILOT_SESSION")
    assert cookie

    r = await client.post("/api/auth/logout")
    assert r.status_code == 204
    assert "DEVPILOT_SESSION=" in r.headers["set-cookie"] and "Max-Age=0" in r.headers["set-cookie"]

    async with env.container.session_factory() as db:
        assert (await db.execute(select(func.count()).select_from(AuthSession))).scalar_one() == 0

    # Replaying the old cookie must not work: the session is gone server-side.
    replay = env.client()
    replay.cookies.set("DEVPILOT_SESSION", cookie)
    assert (await replay.get("/api/auth/me")).status_code == 401


async def test_logout_is_idempotent_without_session(client):
    assert (await client.post("/api/auth/logout")).status_code == 204


async def test_expired_session_is_rejected(env, alice):
    token = alice.cookies.get("DEVPILOT_SESSION")
    async with env.container.session_factory() as db:
        await db.execute(
            update(AuthSession)
            .where(AuthSession.token_hash == hash_session_token(token))
            .values(expires_at=utcnow() - timedelta(seconds=1))
        )
        await db.commit()
    assert (await alice.get("/api/auth/me")).status_code == 401


async def test_session_token_is_stored_hashed(env, alice):
    token = alice.cookies.get("DEVPILOT_SESSION")
    async with env.container.session_factory() as db:
        row = (await db.execute(select(AuthSession))).scalar_one()
    assert row.token_hash == hash_session_token(token) and row.token_hash != token
    assert 6.9 < (row.expires_at - row.created_at).total_seconds() / 86400 < 7.1


async def test_garbage_session_cookie_is_rejected(client):
    client.cookies.set("DEVPILOT_SESSION", "not-a-real-session")
    assert (await client.get("/api/auth/me")).status_code == 401


PROTECTED = [
    ("GET", "/api/auth/me"),
    ("GET", "/api/repos"),
    ("GET", "/api/repos/00000000-0000-0000-0000-000000000001"),
    ("POST", "/api/repos/00000000-0000-0000-0000-000000000001/index"),
    ("GET", "/api/repos/00000000-0000-0000-0000-000000000001/status"),
    ("POST", "/api/chat/sessions"),
    ("GET", "/api/chat/sessions?repositoryId=00000000-0000-0000-0000-000000000001"),
    ("GET", "/api/chat/sessions/00000000-0000-0000-0000-000000000001"),
    ("POST", "/api/chat/sessions/00000000-0000-0000-0000-000000000001/messages"),
]


@pytest.mark.parametrize("method,path", PROTECTED)
async def test_protected_endpoints_return_401_without_session(client, method, path):
    r = await client.request(method, path, json={"content": "x", "repositoryId": "x"})
    assert r.status_code == 401, (method, path, r.text)


async def test_cross_origin_state_changing_request_is_rejected(alice):
    r = await alice.post("/api/auth/logout", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    ok = await alice.post("/api/auth/logout", headers={"Origin": "http://localhost:3000"})
    assert ok.status_code == 204


async def test_oauth_not_configured_gives_clear_503(env):
    from tests.conftest import make_settings
    from app.core.container import build_container
    from app.main import create_app
    import httpx

    settings = make_settings(github_client_id=None, github_client_secret=None)
    container = build_container(settings, embeddings=env.embeddings, engine=env.container.engine)
    app = create_app(settings, container)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        # (no lifespan: container is injected, we only need routing)
        app.state.container = container
        r = await c.get("/oauth2/authorization/github")
    assert r.status_code == 503 and "GITHUB_CLIENT_ID" in r.json()["message"]
