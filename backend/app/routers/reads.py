"""Read endpoints: trace explorer, trace/run/thread detail, feedback list/delete."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..access import WRITE_ROLES, accessible_project_ids, get_project_access
from ..audit import client_ip, record_audit
from ..auth import SessionContext, require_session
from ..db import get_db
from ..errors import ApiError
from ..models import Feedback
from ..queries import (
    RUN_TYPE_VALUES,
    TRACE_STATUS_VALUES,
    find_run,
    find_trace,
    get_thread_detail,
    get_trace_detail,
    list_feedback,
    list_threads,
    list_traces,
)
from ..ratelimit import enforce_query_limit
from ..security import RUN_ID_RE, THREAD_ID_RE, TRACE_ID_RE
from ..timeutil import parse_iso

router = APIRouter(tags=["reads"])


def _scope(
    db: Session, ctx: SessionContext, project_id: str | None
) -> tuple[list[uuid.UUID], uuid.UUID | None]:
    if project_id is not None and project_id != "":
        project, _role = get_project_access(db, ctx.user, project_id)
        return [project.id], project.id
    return accessible_project_ids(db, ctx.user), None


def _parse_time(value: str | None, field: str):
    if value is None or value == "":
        return None
    try:
        return parse_iso(value)
    except (ValueError, TypeError):
        raise ApiError(
            422,
            "validation_error",
            f"Invalid '{field}' timestamp; expected ISO-8601",
            fields={field: "must be an ISO-8601 timestamp"},
        )


@router.get("/traces")
def traces_list(
    project_id: str | None = Query(default=None),
    search: str | None = Query(default=None),
    status: str | None = Query(default=None),
    model: str | None = Query(default=None),
    run_type: str | None = Query(default=None),
    thread_id: str | None = Query(default=None),
    from_: str | None = Query(default=None, alias="from"),
    to: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    if status is not None and status not in TRACE_STATUS_VALUES:
        raise ApiError(
            422,
            "validation_error",
            f"Invalid status; expected one of {', '.join(TRACE_STATUS_VALUES)}",
            fields={"status": f"must be one of {', '.join(TRACE_STATUS_VALUES)}"},
        )
    if run_type is not None and run_type not in RUN_TYPE_VALUES:
        raise ApiError(
            422,
            "validation_error",
            f"Invalid run_type; expected one of {', '.join(RUN_TYPE_VALUES)}",
            fields={"run_type": f"must be one of {', '.join(RUN_TYPE_VALUES)}"},
        )
    from_dt = _parse_time(from_, "from")
    to_dt = _parse_time(to, "to")
    ids, pid = _scope(db, ctx, project_id)
    if pid is not None:
        ids = [pid]
    return list_traces(
        db,
        ids,
        search=(search.strip() if search and search.strip() else None),
        status=status,
        model=(model.strip() if model and model.strip() else None),
        run_type=run_type,
        thread_id=(thread_id if thread_id else None),
        from_dt=from_dt,
        to_dt=to_dt,
        page=page,
        page_size=page_size,
    )


@router.get("/traces/{trace_id}")
def trace_detail(
    trace_id: str,
    project_id: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    ids, pid = _scope(db, ctx, project_id)
    if not TRACE_ID_RE.match(trace_id):
        raise ApiError(404, "trace_not_found", "Trace not found")
    detail = get_trace_detail(db, ids, trace_id, project_id=pid)
    if detail is None:
        raise ApiError(404, "trace_not_found", "Trace not found")
    return detail


@router.get("/runs/{run_id}")
def run_detail(
    run_id: str,
    project_id: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    ids, pid = _scope(db, ctx, project_id)
    if not RUN_ID_RE.match(run_id):
        raise ApiError(404, "run_not_found", "Run not found")
    detail = find_run(db, ids, run_id, project_id=pid)
    if detail is None:
        raise ApiError(404, "run_not_found", "Run not found")
    return detail


@router.get("/threads")
def threads_list(
    project_id: str | None = Query(default=None),
    search: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    ids, pid = _scope(db, ctx, project_id)
    if pid is not None:
        ids = [pid]
    return list_threads(
        db,
        ids,
        search=(search.strip() if search and search.strip() else None),
        page=page,
        page_size=page_size,
    )


@router.get("/threads/{thread_id}")
def thread_detail(
    thread_id: str,
    project_id: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    ids, pid = _scope(db, ctx, project_id)
    if not THREAD_ID_RE.match(thread_id):
        raise ApiError(404, "thread_not_found", "Thread not found")
    detail = get_thread_detail(db, ids, thread_id, project_id=pid)
    if detail is None:
        raise ApiError(404, "thread_not_found", "Thread not found")
    return detail


@router.get("/feedback")
def feedback_list(
    project_id: str | None = Query(default=None),
    run_id: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_query_limit),
) -> dict:
    ids, pid = _scope(db, ctx, project_id)
    return list_feedback(db, ids, run_id=(run_id or None), project_id=pid)


@router.delete("/feedback/{feedback_id}", status_code=204)
def delete_feedback(
    feedback_id: str,
    request: Request,
    project_id: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
):
    try:
        fid = uuid.UUID(str(feedback_id))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(404, "feedback_not_found", "Feedback not found")
    if project_id is not None and project_id != "":
        project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
        fb = db.execute(
            select(Feedback).where(
                Feedback.id == fid, Feedback.project_id == project.id
            )
        ).scalar_one_or_none()
        if fb is None:
            raise ApiError(404, "feedback_not_found", "Feedback not found")
    else:
        fb = db.get(Feedback, fid)
        if fb is None:
            raise ApiError(404, "feedback_not_found", "Feedback not found")
        # Inherit the 404 for inaccessible projects and 403 for read-only members.
        project, _role = get_project_access(
            db, ctx.user, fb.project_id, roles=WRITE_ROLES, not_found_code="feedback_not_found"
        )
    try:
        db.delete(fb)
        record_audit(
            db,
            action="feedback_delete",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="feedback",
            target_id=str(fb.id),
            ip=client_ip(request),
            metadata={
                "project_id": str(project.id),
                "run_id": fb.run_id,
                "trace_id": fb.trace_id,
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return Response(status_code=204)
