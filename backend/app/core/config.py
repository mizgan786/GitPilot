"""Application settings, loaded from environment variables / ``backend/.env``."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Values that appear in .env.example and must never be accepted as real secrets.
_PLACEHOLDER_SECRETS = {"", "change-me", "changeme", "replace-me", "your-secret-key"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- General -----------------------------------------------------------
    environment: Literal["development", "production", "test"] = "development"
    log_level: str = "INFO"

    # --- Database ----------------------------------------------------------
    database_url: str = "postgresql://gitpilot:gitpilot@localhost:5432/gitpilot"

    # --- OpenAI ------------------------------------------------------------
    openai_api_key: SecretStr | None = None
    openai_chat_model: str = "gpt-5.4-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    # Fixed by the database schema (``code_chunks.embedding vector(1536)``).
    embedding_dimensions: int = 1536

    # --- GitHub OAuth ------------------------------------------------------
    github_client_id: str | None = None
    github_client_secret: SecretStr | None = None
    # Must match the callback URL registered on the GitHub OAuth app. By default
    # it goes through the Next.js rewrite so the session cookie is first-party.
    github_redirect_uri: str = "http://localhost:3000/login/oauth2/code/github"
    github_scopes: str = "read:user repo"
    github_api_base_url: str = "https://api.github.com"
    github_max_repo_pages: int = 10
    github_api_delay_ms: int = 50
    github_fetch_concurrency: int = 4
    github_max_retries: int = 3

    # --- Frontend / CORS / cookies ------------------------------------------
    frontend_url: str = "http://localhost:3000"
    cors_allowed_origins: str = "http://localhost:3000"
    session_cookie_name: str = "DEVPILOT_SESSION"
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    session_expire_days: int = Field(default=7, ge=1)

    # --- Secrets -----------------------------------------------------------
    secret_key: SecretStr = SecretStr("")
    token_encryption_key: SecretStr = SecretStr("")

    # --- Indexing / RAG ----------------------------------------------------
    indexing_max_file_bytes: int = 102_400
    indexing_chunk_size: int = 800
    indexing_chunk_overlap: int = 100
    indexing_batch_size: int = 32
    indexing_progress_every_n_files: int = 5
    rag_top_k: int = 8
    stream_timeout_seconds: int = 180

    @field_validator("openai_api_key", "github_client_id", "github_client_secret", mode="before")
    @classmethod
    def _blank_is_unset(cls, value):
        """`OPENAI_API_KEY=` in .env means "not configured", not an empty key."""
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("frontend_url", "github_api_base_url")
    @classmethod
    def _strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("secret_key", "token_encryption_key")
    @classmethod
    def _reject_placeholders(cls, value: SecretStr) -> SecretStr:
        raw = value.get_secret_value().strip()
        if raw.lower() in _PLACEHOLDER_SECRETS:
            raise ValueError(
                "must be set to a real random value (see backend/.env.example "
                "for the command that generates one)"
            )
        if len(raw) < 16:
            raise ValueError("must be at least 16 characters long")
        return value

    @model_validator(mode="after")
    def _validate_cookie_policy(self) -> "Settings":
        if self.cookie_samesite == "none" and not self.cookie_secure:
            raise ValueError("COOKIE_SAMESITE=none requires COOKIE_SECURE=true")
        if self.indexing_chunk_overlap >= self.indexing_chunk_size:
            raise ValueError("INDEXING_CHUNK_OVERLAP must be smaller than INDEXING_CHUNK_SIZE")
        return self

    @property
    def cors_origins(self) -> list[str]:
        origins = [o.strip().rstrip("/") for o in self.cors_allowed_origins.split(",")]
        return [o for o in origins if o]

    @property
    def trusted_origins(self) -> set[str]:
        """Origins allowed to send state-changing requests (CORS + the frontend)."""
        return {*self.cors_origins, self.frontend_url}

    @property
    def session_max_age_seconds(self) -> int:
        return self.session_expire_days * 24 * 60 * 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
