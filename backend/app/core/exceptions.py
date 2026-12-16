"""Application error types and the consistent JSON error envelope.

Every error response has the shape::

    {"error": {"code": "...", "message": "...", "details": {...}, "request_id": "..."}}

Unexpected exceptions are logged with full detail but returned to clients as a
generic 500, so internal information never leaks.
"""

from __future__ import annotations

from typing import Any

import structlog
from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = structlog.get_logger(__name__)


class AppError(Exception):
    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    code: str = "internal_error"
    headers: dict[str, str] | None = None

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = details or {}


class NotFoundError(AppError):
    status_code = status.HTTP_404_NOT_FOUND
    code = "not_found"


class AuthenticationError(AppError):
    status_code = status.HTTP_401_UNAUTHORIZED
    code = "unauthenticated"
    headers = {"WWW-Authenticate": "Bearer"}


class PermissionDeniedError(AppError):
    status_code = status.HTTP_403_FORBIDDEN
    code = "permission_denied"


class ConflictError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "conflict"


class RateLimitedError(AppError):
    status_code = status.HTTP_429_TOO_MANY_REQUESTS
    code = "rate_limited"


class UnprocessableError(AppError):
    status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    code = "unprocessable"


class ConfigurationError(AppError):
    """A required integration (API key, URL…) is not configured."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    code = "integration_not_configured"


class ExternalServiceError(AppError):
    """An upstream provider (Tavily, Firecrawl, OpenAI, Hindsight…) failed."""

    status_code = status.HTTP_502_BAD_GATEWAY
    code = "external_service_error"


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def error_body(
    request: Request, code: str, message: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "error": {
            "code": code,
            "message": message,
            "details": details or {},
            "request_id": _request_id(request),
        }
    }


async def _app_error_handler(request: Request, exc: AppError) -> JSONResponse:
    log = logger.error if exc.status_code >= 500 else logger.info
    log("app_error", code=exc.code, status=exc.status_code, message=exc.message)
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(request, exc.code, exc.message, exc.details),
        headers=exc.headers,
    )


async def _http_error_handler(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = {
        404: "not_found",
        405: "method_not_allowed",
        401: "unauthenticated",
        403: "permission_denied",
    }.get(exc.status_code, "http_error")
    return JSONResponse(
        status_code=exc.status_code,
        content=error_body(request, code, str(exc.detail)),
        headers=getattr(exc, "headers", None),
    )


async def _validation_error_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = [
        {"loc": list(e.get("loc", [])), "msg": e.get("msg"), "type": e.get("type")}
        for e in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content=error_body(
            request, "validation_error", "Request validation failed.", {"errors": errors}
        ),
    )


def db_error_sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


# Postgres SQLSTATE → (status, code, safe message). Constraint names, SQL and
# values are logged but never returned to clients.
_DB_ERRORS: dict[str, tuple[int, str, str]] = {
    "23505": (409, "conflict", "A record with these values already exists."),
    "23503": (409, "conflict", "A referenced record does not exist."),
    "23514": (422, "constraint_violation", "The request violates a data constraint."),
    "23502": (422, "constraint_violation", "A required value is missing."),
    "22001": (422, "constraint_violation", "A value is too long."),
    "42501": (403, "permission_denied", "You do not have permission to perform this action."),
}


async def _db_error_handler(request: Request, exc: DBAPIError) -> JSONResponse:
    sqlstate = db_error_sqlstate(exc)
    mapped = _DB_ERRORS.get(sqlstate or "")
    if mapped is None:
        logger.exception("database_error", sqlstate=sqlstate, path=request.url.path)
        return JSONResponse(
            status_code=500,
            content=error_body(request, "internal_error", "An unexpected error occurred."),
        )
    status_code, code, message = mapped
    constraint = getattr(exc.orig.__cause__, "constraint_name", None) if exc.orig else None
    logger.info("database_constraint", sqlstate=sqlstate, constraint=constraint)
    return JSONResponse(status_code=status_code, content=error_body(request, code, message))


async def _unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled_exception", path=request.url.path)
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content=error_body(request, "internal_error", "An unexpected error occurred."),
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(DBAPIError, _db_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _unhandled_error_handler)
