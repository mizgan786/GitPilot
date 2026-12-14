from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.encryption import TokenCipher, TokenDecryptionError
from app.core.errors import NotFoundError, UnauthorizedError
from app.core.security import generate_session_token, hash_session_token
from app.models import AuthSession, User
from app.utils.time import utcnow

logger = logging.getLogger(__name__)


class UserService:
    def __init__(self, cipher: TokenCipher, session_expire_days: int) -> None:
        self._cipher = cipher
        self._session_ttl = timedelta(days=session_expire_days)

    # ----------------------------------------------------------------- users
    async def upsert_from_github(
        self, session: AsyncSession, profile: dict[str, Any], access_token: str, scopes: str
    ) -> User:
        """Create or update the user for a GitHub profile; the token is stored encrypted."""
        github_id = int(profile["id"])
        login = str(profile["login"])
        now = utcnow()
        values = {
            "github_username": login,
            "display_name": str(profile.get("name") or login),
            "avatar_url": profile.get("avatar_url"),
            "access_token": self._cipher.encrypt(access_token),
            "token_scopes": scopes or None,
            "updated_at": now,
        }
        stmt = (
            pg_insert(User)
            .values(id=uuid.uuid4(), github_id=github_id, created_at=now, **values)
            .on_conflict_do_update(index_elements=[User.github_id], set_=values)
            .returning(User)
        )
        user = (await session.execute(stmt.execution_options(populate_existing=True))).scalar_one()
        return user

    async def require_by_id(self, session: AsyncSession, user_id: uuid.UUID) -> User:
        user = await session.get(User, user_id)
        if user is None:
            raise NotFoundError("User not found")
        return user

    def decrypt_access_token(self, user: User) -> str:
        try:
            return self._cipher.decrypt(user.access_token)
        except TokenDecryptionError as exc:
            logger.error("%s (user %s)", exc, user.id)
            raise UnauthorizedError("Your GitHub authorization is no longer readable. Please sign in again.") from exc

    # -------------------------------------------------------------- sessions
    async def create_session(self, session: AsyncSession, user_id: uuid.UUID) -> tuple[str, AuthSession]:
        """Returns ``(raw_cookie_token, row)``. Only the hash of the token is persisted."""
        now = utcnow()
        # Opportunistic cleanup of expired sessions keeps the table small.
        await session.execute(delete(AuthSession).where(AuthSession.expires_at <= now))
        token = generate_session_token()
        row = AuthSession(
            user_id=user_id, token_hash=hash_session_token(token), expires_at=now + self._session_ttl
        )
        session.add(row)
        await session.flush()
        return token, row

    async def user_for_session_token(self, session: AsyncSession, token: str | None) -> User | None:
        if not token:
            return None
        stmt = (
            select(User)
            .join(AuthSession, AuthSession.user_id == User.id)
            .where(AuthSession.token_hash == hash_session_token(token), AuthSession.expires_at > utcnow())
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def delete_session(self, session: AsyncSession, token: str | None) -> None:
        if token:
            await session.execute(
                delete(AuthSession).where(AuthSession.token_hash == hash_session_token(token))
            )
