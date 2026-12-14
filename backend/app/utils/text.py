"""Small text helpers shared across services."""

from __future__ import annotations

import re

_SECRET_PATTERNS = re.compile(
    r"(sk-[A-Za-z0-9_\-\*]{6,}|gh[pousr]_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,})"
)


def safe_error_message(exc: BaseException, limit: int = 2000) -> str:
    """User-visible error text with anything resembling an API key/token redacted."""
    text = str(exc).strip() or type(exc).__name__
    text = _SECRET_PATTERNS.sub("[redacted]", text)
    return text if len(text) <= limit else text[: limit - 1] + "…"
