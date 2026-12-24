"""OTLP/HTTP traces endpoint (protobuf + JSON, optional gzip)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy.orm import Session

from ..auth import ApiKeyContext, require_api_key
from ..config import Settings, get_settings
from ..db import get_db
from ..errors import ApiError
from ..http import read_raw_body
from ..otlp import (
    build_otlp_response,
    content_kind,
    count_spans,
    decode_body,
    enqueue_otlp,
    parse_request,
)
from ..ratelimit import enforce_otlp_limit

router = APIRouter(prefix="/otlp", tags=["otlp"])


@router.post("/v1/traces")
async def ingest_otlp_traces(
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(enforce_otlp_limit),
):
    raw = await read_raw_body(request, settings.otlp_max_body_bytes)
    kind = content_kind(request.headers.get("content-type"))
    body = decode_body(raw, request.headers.get("content-encoding"), settings.otlp_max_body_bytes)
    parsed = parse_request(body, kind)
    if count_spans(parsed) == 0:
        raise ApiError(400, "validation_error", "OTLP request contains no spans")

    accepted, rejected, error_message = await run_in_threadpool(
        enqueue_otlp,
        db,
        project_id=ctx.project_id,
        request=parsed,
        settings=settings,
    )
    content, media_type = build_otlp_response(
        kind, rejected=rejected, error_message=error_message
    )
    return Response(
        content=content,
        status_code=200,
        media_type=media_type,
        headers={"Cache-Control": "no-store"},
    )
