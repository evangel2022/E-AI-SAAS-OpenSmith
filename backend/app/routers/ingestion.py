"""Run ingestion API: single create/update/end + batch (durable enqueue only)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ..auth import ApiKeyContext, require_api_key
from ..config import Settings, get_settings
from ..db import get_db
from ..http import read_json_body
from ..ingestion import (
    enqueue_batch,
    enqueue_create,
    enqueue_end,
    enqueue_update,
)
from ..ratelimit import enforce_ingest_limit

router = APIRouter(tags=["ingestion"])


@router.post("/runs/batch")
async def ingest_batch(
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(enforce_ingest_limit),
):
    body = await read_json_body(request, settings.max_batch_bytes)
    result = await run_in_threadpool(
        enqueue_batch, db, ctx.project_id, body, settings
    )
    return JSONResponse(status_code=202, content=result)


@router.post("/runs", status_code=202)
async def create_run(
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(enforce_ingest_limit),
):
    body = await read_json_body(request, settings.max_run_body_bytes)
    result = await run_in_threadpool(
        enqueue_create, db, ctx.project_id, body, settings
    )
    return JSONResponse(status_code=202, content=result)


@router.patch("/runs/{run_id}", status_code=202)
async def update_run(
    run_id: str,
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(enforce_ingest_limit),
):
    body = await read_json_body(request, settings.max_run_body_bytes)
    result = await run_in_threadpool(
        enqueue_update, db, ctx.project_id, run_id, body, settings
    )
    return JSONResponse(status_code=202, content=result)


@router.post("/runs/{run_id}/end", status_code=202)
async def end_run(
    run_id: str,
    request: Request,
    ctx: ApiKeyContext = Depends(require_api_key),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    _rate_limit: None = Depends(enforce_ingest_limit),
):
    # The end body is optional: an empty body means {"status": "succeeded"}.
    body = await read_json_body(request, settings.max_run_body_bytes, allow_empty=True)
    result = await run_in_threadpool(
        enqueue_end, db, ctx.project_id, run_id, body, settings
    )
    return JSONResponse(status_code=202, content=result)
