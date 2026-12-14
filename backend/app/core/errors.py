"""Domain exceptions and the JSON error format the frontend expects.

The frontend reads ``data.message ?? data.error`` from error bodies, so every
error response carries ``status``, ``error``, ``message`` and ``timestamp``
(the same shape the Spring backend produced).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    status_code: int = 500

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class BadRequestError(AppError):
    status_code = 400


class UnauthorizedError(AppError):
    status_code = 401


class ForbiddenError(AppError):
    status_code = 403


class NotFoundError(AppError):
    status_code = 404


class BadGatewayError(AppError):
    """An upstream service (GitHub / OpenAI) failed."""

    status_code = 502


class ServiceUnavailableError(AppError):
    """A required feature is not configured (e.g. missing API key)."""

    status_code = 503


def error_body(status: int, message: str) -> dict[str, object]:
    return {
        "status": status,
        "error": HTTPStatus(status).phrase,
        "message": message,
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def error_response(status: int, message: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(error_body(status, message), status_code=status, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return error_response(exc.status_code, exc.message)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
        first = exc.errors()[0] if exc.errors() else None
        if first:
            location = [str(p) for p in first.get("loc", ()) if p not in ("body", "query", "path")]
            field = ".".join(location)
            message = f"{field}: {first.get('msg')}" if field else str(first.get("msg"))
        else:
            message = "Validation failed"
        return error_response(400, message)

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        message = exc.detail if isinstance(exc.detail, str) else HTTPStatus(exc.status_code).phrase
        return error_response(exc.status_code, message)

    @app.exception_handler(Exception)
    async def _unexpected(_: Request, exc: Exception) -> JSONResponse:
        # Details go to the log, never to the client.
        logger.exception("Unhandled error", exc_info=exc)
        return error_response(500, "Unexpected error")
