"""Raw-body reading with hard size limits (413) and safe JSON parsing."""

from __future__ import annotations

import json
from typing import Any

from fastapi import Request

from .errors import ApiError

_CHUNK = 64 * 1024


def _too_large(limit: int) -> ApiError:
    return ApiError(
        413,
        "payload_too_large",
        f"Request body exceeds the maximum size of {limit} bytes",
    )


async def read_raw_body(request: Request, limit: int) -> bytes:
    """Read the raw request body, rejecting anything over ``limit`` bytes.

    Both the Content-Length header (fast path) and the actual streamed bytes
    are enforced, so chunked/lying clients cannot bypass the limit.
    """

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError:
            declared = 0
        if declared > limit:
            raise _too_large(limit)

    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        size += len(chunk)
        if size > limit:
            raise _too_large(limit)
        chunks.append(chunk)
    return b"".join(chunks)


def _reject_constant(value: str) -> Any:
    raise ValueError(f"invalid JSON constant {value}")


def parse_json_bytes(raw: bytes, *, allow_empty: bool = False) -> Any:
    if not raw or not raw.strip():
        if allow_empty:
            return {}
        raise ApiError(400, "validation_error", "Request body is empty")
    try:
        return json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        raise ApiError(400, "validation_error", "Malformed JSON body")


async def read_json_body(
    request: Request, limit: int, *, allow_empty: bool = False
) -> Any:
    raw = await read_raw_body(request, limit)
    return parse_json_bytes(raw, allow_empty=allow_empty)
