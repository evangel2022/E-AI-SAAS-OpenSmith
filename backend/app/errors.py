"""Consistent error envelope and exception types.

Every non-2xx JSON response from the API has the shape::

    {"error": {"code": "...", "message": "...", "fields": {...}}}
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("opensmith.errors")


def error_body(
    code: str, message: str, fields: dict[str, Any] | None = None
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if fields:
        err["fields"] = fields
    return {"error": err}


class ApiError(Exception):
    """Raised by services/routers to produce a contract-shaped error response."""

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        *,
        fields: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.fields = fields
        self.headers = headers


def validation_fields(errors: list[dict[str, Any]]) -> dict[str, str]:
    """Turn pydantic/FastAPI error locations into a ``fields`` mapping."""

    fields: dict[str, str] = {}
    for item in errors:
        loc = item.get("loc") or ()
        parts: list[str] = []
        for piece in loc:
            if piece in ("body", "query", "path", "header", "cookie"):
                continue
            parts.append(str(piece))
        key = ".".join(parts) or "body"
        msg = item.get("msg") or "Invalid value"
        if key not in fields:
            fields[key] = msg
    return fields


def _first_validation_error(errors: list[dict[str, Any]]) -> ApiError:
    fields = validation_fields(errors)
    if fields:
        key = next(iter(fields))
        message = f"Invalid value for '{key}': {fields[key]}"
    else:
        message = "Request validation failed"
    return ApiError(422, "validation_error", message, fields=fields)


def install_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(exc.code, exc.message, exc.fields),
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def _request_validation(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        api_error = _first_validation_error(list(exc.errors()))
        return JSONResponse(
            status_code=api_error.status_code,
            content=error_body(api_error.code, api_error.message, api_error.fields),
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(
        _request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code_map = {
            400: "validation_error",
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            405: "method_not_allowed",
            409: "conflict",
            413: "payload_too_large",
            415: "unsupported_media_type",
            422: "validation_error",
            429: "too_many_requests",
            503: "not_ready",
        }
        code = code_map.get(exc.status_code, "http_error")
        detail = exc.detail
        message = detail if isinstance(detail, str) else "Request failed"
        if exc.status_code == 404 and message in ("Not Found", "Not found"):
            message = "The requested resource was not found"
        headers = getattr(exc, "headers", None)
        return JSONResponse(
            status_code=exc.status_code,
            content=error_body(code, message),
            headers=headers,
        )

    @app.exception_handler(OperationalError)
    @app.exception_handler(DBAPIError)
    async def _database_error(_request: Request, exc: Exception) -> JSONResponse:
        logger.error("database error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content=error_body(
                "database_unavailable",
                "The database is temporarily unavailable; please retry.",
            ),
        )

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:
        # Never include the exception text in the response (it could echo data).
        logger.exception("unhandled error: %s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content=error_body("internal_error", "An unexpected error occurred."),
        )
