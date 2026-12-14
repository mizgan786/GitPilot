"""Session-token and OAuth-state helpers."""

from __future__ import annotations

import hashlib
import secrets

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

OAUTH_STATE_COOKIE = "gitpilot_oauth_state"
OAUTH_STATE_MAX_AGE_SECONDS = 10 * 60
_STATE_SALT = "gitpilot.oauth-state.v1"


def generate_session_token() -> str:
    """Opaque, unguessable value placed in the HTTP-only session cookie."""
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    """Only this hash is stored, so a database leak does not expose live sessions."""
    return hashlib.sha256(token.encode()).hexdigest()


def new_oauth_state() -> str:
    return secrets.token_urlsafe(24)


def sign_oauth_state(secret: str, state: str) -> str:
    return URLSafeTimedSerializer(secret, salt=_STATE_SALT).dumps(state)


def verify_oauth_state(secret: str, signed: str | None, presented: str | None) -> bool:
    """True only if the signed cookie is authentic, fresh, and equals the ``state`` query param."""
    if not signed or not presented:
        return False
    try:
        original = URLSafeTimedSerializer(secret, salt=_STATE_SALT).loads(
            signed, max_age=OAUTH_STATE_MAX_AGE_SECONDS
        )
    except (BadSignature, SignatureExpired):
        return False
    return secrets.compare_digest(str(original), presented)
