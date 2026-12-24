"""Feedback creation: dual auth (project API key or cookie session + CSRF)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from ..auth import authenticate_api_key, authenticate_session
from ..config import get_settings
from ..db import get_db
from ..feedback_service import create_feedback, resolve_feedback_project
from ..http import read_json_body
from ..ingestion import pydantic_error_fields
from ..ratelimit import enforce_feedback_limit
from ..schemas import FeedbackIn

router = APIRouter(tags=["feedback"])


@router.post("/feedback")
async def submit_feedback(request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    body = await read_json_body(request, settings.max_feedback_body_bytes)
    if not isinstance(body, dict):
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": "Request body must be a JSON object",
                    "fields": {"body": "must be an object"},
                }
            },
        )
    try:
        data = FeedbackIn.model_validate(body)
    except ValidationError as exc:
        fields = pydantic_error_fields(exc)
        first = next(iter(fields), "body")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "validation_error",
                    "message": f"Invalid value for '{first}': {fields[first]}",
                    "fields": fields,
                }
            },
        )

    header_idem = request.headers.get("idempotency-key")
    has_api_key = (
        request.headers.get("authorization") is not None
        or request.headers.get("x-api-key") is not None
    )

    def _work():
        if has_api_key:
            api_ctx = authenticate_api_key(db, request)
            enforce_feedback_limit(request, db, api_key_id=api_ctx.key.id)
            project = resolve_feedback_project(
                db,
                data=data,
                user=None,
                api_key=api_ctx.key,
                api_key_project=api_ctx.project,
            )
            return create_feedback(
                db,
                data=data,
                project=project,
                user=None,
                api_key=api_ctx.key,
                settings=settings,
                header_idempotency_key=header_idem,
            )
        sctx = authenticate_session(db, request)
        enforce_feedback_limit(request, db, api_key_id=None, user_id=sctx.user.id)
        project = resolve_feedback_project(
            db,
            data=data,
            user=sctx.user,
            api_key=None,
            api_key_project=None,
        )
        return create_feedback(
            db,
            data=data,
            project=project,
            user=sctx.user,
            api_key=None,
            settings=settings,
            header_idempotency_key=header_idem,
        )

    feedback, deduplicated = await run_in_threadpool(_work)
    return JSONResponse(
        status_code=200 if deduplicated else 201,
        content={"feedback": feedback, "deduplicated": deduplicated},
    )
