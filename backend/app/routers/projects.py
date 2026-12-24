"""Projects, API keys, export and bulk project data deletion."""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi import APIRouter, Body, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from ..access import (
    WRITE_ROLES,
    accessible_project_ids,
    get_project_access,
    pick_writable_workspace,
)
from ..audit import client_ip, record_audit
from ..auth import SessionContext, require_session
from ..config import get_settings
from ..db import SessionLocal, get_db
from ..errors import ApiError
from ..export import export_filename, iter_export
from ..models import (
    ApiKey,
    Feedback,
    IngestionBatch,
    IngestionJob,
    Project,
    Run,
    Thread,
    Trace,
)
from ..schemas import ApiKeyCreateIn, ApiKeyRotateIn, ProjectCreateIn, ProjectPatchIn
from ..ratelimit import enforce_export_limit
from ..security import generate_api_key, new_uuid, slugify
from ..serializers import api_key_dict, project_dict
from ..timeutil import iso, utcnow

logger = logging.getLogger("opensmith.projects")

router = APIRouter(tags=["projects"])


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def _unique_project_slug(db: Session, base: str) -> str:
    candidate = base
    suffix = 2
    while (
        db.execute(select(Project.id).where(Project.slug == candidate)).first() is not None
    ):
        candidate = f"{base[:70]}-{suffix}"
        suffix += 1
    return candidate


@router.get("/projects")
def list_projects(
    ctx: SessionContext = Depends(require_session), db: Session = Depends(get_db)
) -> dict:
    ids = accessible_project_ids(db, ctx.user)
    if not ids:
        return {"items": []}
    rows = (
        db.execute(
            select(Project)
            .where(Project.id.in_(ids))
            .order_by(Project.created_at.asc(), Project.id.asc())
        )
        .scalars()
        .all()
    )
    return {"items": [project_dict(p) for p in rows]}


@router.post("/projects", status_code=201)
def create_project(
    payload: ProjectCreateIn,
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    choice = pick_writable_workspace(db, ctx.user, payload.workspace_id)
    if payload.slug is not None:
        taken = db.execute(
            select(Project.id).where(Project.slug == payload.slug)
        ).first()
        if taken is not None:
            raise ApiError(
                409,
                "slug_taken",
                "A project with this slug already exists; choose another slug",
                fields={"slug": "already in use"},
            )
        slug = payload.slug
    else:
        slug = _unique_project_slug(db, slugify(payload.name, fallback="project"))
    now = utcnow()
    project = Project(
        id=new_uuid(),
        workspace_id=choice.workspace.id,
        organization_id=choice.organization.id,
        name=payload.name,
        slug=slug,
        description=payload.description or "",
        status="active",
        retention_days=payload.retention_days,
        created_at=now,
        updated_at=now,
    )
    try:
        db.add(project)
        record_audit(
            db,
            action="project_create",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="project",
            target_id=str(project.id),
            ip=client_ip(request),
            metadata={"name": project.name, "slug": project.slug},
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ApiError(
            409,
            "slug_taken",
            "A project with this slug already exists; choose another slug",
            fields={"slug": "already in use"},
        )
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {"project": project_dict(project)}


@router.get("/projects/{project_id}")
def get_project(
    project_id: str,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id)
    return {"project": project_dict(project)}


@router.patch("/projects/{project_id}")
def patch_project(
    project_id: str,
    payload: ProjectPatchIn,
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
    present = payload.model_fields_set
    errors: dict[str, str] = {}
    for field in ("name", "description", "status"):
        if field in present and getattr(payload, field) is None:
            errors[field] = "must not be null"
    if errors:
        raise ApiError(422, "validation_error", "Invalid project update", fields=errors)

    if "name" in present and payload.name is not None:
        project.name = payload.name.strip()
    if "description" in present and payload.description is not None:
        project.description = payload.description
    if "status" in present and payload.status is not None:
        project.status = payload.status
    if "retention_days" in present:
        project.retention_days = payload.retention_days
    project.updated_at = utcnow()
    try:
        record_audit(
            db,
            action="project_update",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="project",
            target_id=str(project.id),
            ip=client_ip(request),
            metadata={
                "fields": sorted(present),
                "name": project.name,
                "status": project.status,
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {"project": project_dict(project)}


# ---------------------------------------------------------------------------
# API keys
# ---------------------------------------------------------------------------


def _get_key(
    db: Session, project_id: uuid.UUID, key_id: str
) -> ApiKey:
    try:
        kid = uuid.UUID(str(key_id))
    except (ValueError, AttributeError, TypeError):
        raise ApiError(404, "api_key_not_found", "API key not found")
    key = db.execute(
        select(ApiKey).where(ApiKey.id == kid, ApiKey.project_id == project_id).with_for_update()
    ).scalar_one_or_none()
    if key is None:
        raise ApiError(404, "api_key_not_found", "API key not found")
    return key


@router.get("/projects/{project_id}/api-keys")
def list_api_keys(
    project_id: str,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
    rows = (
        db.execute(
            select(ApiKey)
            .where(ApiKey.project_id == project.id)
            .order_by(ApiKey.created_at.desc(), ApiKey.id.desc())
        )
        .scalars()
        .all()
    )
    return {"items": [api_key_dict(k) for k in rows]}


@router.post("/projects/{project_id}/api-keys", status_code=201)
def create_api_key(
    project_id: str,
    payload: ApiKeyCreateIn,
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
    full_key, prefix, last4, key_hash = generate_api_key()
    now = utcnow()
    key = ApiKey(
        id=new_uuid(),
        project_id=project.id,
        name=payload.name,
        prefix=prefix,
        last4=last4,
        key_hash=key_hash,
        scopes=list(payload.scopes),
        status="active",
        rotated_from_id=None,
        created_by_user_id=ctx.user.id,
        created_at=now,
    )
    try:
        db.add(key)
        record_audit(
            db,
            action="api_key_create",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="api_key",
            target_id=str(key.id),
            ip=client_ip(request),
            metadata={
                "project_id": str(project.id),
                "name": key.name,
                "prefix": key.prefix,
                "last4": key.last4,
                "scopes": list(key.scopes or []),
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    # The full key is returned exactly once, here.
    return {"api_key": api_key_dict(key), "key": full_key}


@router.post("/projects/{project_id}/api-keys/{key_id}/rotate")
def rotate_api_key(
    project_id: str,
    key_id: str,
    request: Request,
    payload: ApiKeyRotateIn | None = Body(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
    old = _get_key(db, project.id, key_id)
    if old.status != "active":
        raise ApiError(
            409,
            "invalid_transition",
            "A revoked API key cannot be rotated; create a new key instead",
        )
    now = utcnow()
    full_key, prefix, last4, key_hash = generate_api_key()
    new_name = (payload.name if payload is not None and payload.name else None) or old.name
    new_key = ApiKey(
        id=new_uuid(),
        project_id=project.id,
        name=new_name,
        prefix=prefix,
        last4=last4,
        key_hash=key_hash,
        scopes=list(old.scopes or ["ingest"]),
        status="active",
        rotated_from_id=old.id,
        created_by_user_id=ctx.user.id,
        created_at=now,
    )
    try:
        old.status = "revoked"
        old.revoked_at = now
        db.add(new_key)
        record_audit(
            db,
            action="api_key_rotate",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="api_key",
            target_id=str(new_key.id),
            ip=client_ip(request),
            metadata={
                "project_id": str(project.id),
                "name": new_key.name,
                "prefix": new_key.prefix,
                "last4": new_key.last4,
                "rotated_from_id": str(old.id),
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {
        "api_key": api_key_dict(new_key),
        "key": full_key,
        "revoked_key_id": str(old.id),
    }


@router.delete("/projects/{project_id}/api-keys/{key_id}")
def revoke_api_key(
    project_id: str,
    key_id: str,
    request: Request,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
    key = _get_key(db, project.id, key_id)
    already_revoked = key.status != "active"
    if key.status == "active":
        key.status = "revoked"
        key.revoked_at = utcnow()
    try:
        record_audit(
            db,
            action="api_key_revoke",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="api_key",
            target_id=str(key.id),
            ip=client_ip(request),
            metadata={
                "project_id": str(project.id),
                "prefix": key.prefix,
                "last4": key.last4,
                "already_revoked": already_revoked,
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {"api_key": api_key_dict(key)}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


@router.get("/projects/{project_id}/export")
def export_project(
    project_id: str,
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
    _rate_limit: None = Depends(enforce_export_limit),
):
    project, _role = get_project_access(db, ctx.user, project_id)
    now = utcnow()
    filename = export_filename(project.slug, now)
    project_id_value = project.id

    def _stream():
        session = SessionLocal()
        try:
            fresh = session.get(Project, project_id_value)
            if fresh is None:
                return
            yield from iter_export(session, fresh, now=now)
        except Exception as exc:  # noqa: BLE001 - headers already sent
            logger.error("export stream failed: %s: %s", type(exc).__name__, str(exc)[:200])
        finally:
            session.close()

    return StreamingResponse(
        _stream(),
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
    )


# ---------------------------------------------------------------------------
# Bulk project data deletion
# ---------------------------------------------------------------------------


@router.delete("/projects/{project_id}/data")
def delete_project_data(
    project_id: str,
    request: Request,
    confirm: str | None = Query(default=None),
    ctx: SessionContext = Depends(require_session),
    db: Session = Depends(get_db),
) -> dict:
    project, _role = get_project_access(db, ctx.user, project_id, roles=WRITE_ROLES)
    if confirm is None or confirm != project.slug:
        raise ApiError(
            400,
            "validation_error",
            "Typed confirmation is required: pass confirm=<project slug>",
            fields={"confirm": "must equal the project slug"},
        )
    pid = project.id
    now = utcnow()
    try:
        # Lock the project row: new enqueues take FOR SHARE and wait; this
        # deletion takes FOR UPDATE.  Delete queued/claimed jobs first so an
        # in-flight worker finishes (or is skipped) before we count and remove
        # trace data.
        db.execute(select(Project).where(Project.id == pid).with_for_update())

        deleted_jobs = (
            db.execute(
                delete(IngestionJob)
                .where(IngestionJob.project_id == pid)
                .returning(IngestionJob.id)
            )
            .scalars()
            .all()
        )
        deleted_batches = (
            db.execute(
                delete(IngestionBatch)
                .where(IngestionBatch.project_id == pid)
                .returning(IngestionBatch.id)
            )
            .scalars()
            .all()
        )

        def _count(model: Any) -> int:
            return int(
                db.execute(
                    select(func.count()).select_from(model).where(model.project_id == pid)
                ).scalar_one()
            )

        feedback_count = _count(Feedback)
        run_count = _count(Run)
        trace_count = _count(Trace)
        thread_count = _count(Thread)

        db.execute(delete(Feedback).where(Feedback.project_id == pid))
        db.execute(delete(Run).where(Run.project_id == pid))
        db.execute(delete(Trace).where(Trace.project_id == pid))
        db.execute(delete(Thread).where(Thread.project_id == pid))
        record_audit(
            db,
            action="project_data_delete",
            actor_type="user",
            actor_user_id=ctx.user.id,
            organization_id=project.organization_id,
            target_type="project",
            target_id=str(project.id),
            ip=client_ip(request),
            metadata={
                "project_id": str(project.id),
                "slug": project.slug,
                "deleted": {
                    "traces": trace_count,
                    "runs": run_count,
                    "threads": thread_count,
                    "feedback": feedback_count,
                    "jobs": len(deleted_jobs),
                    "batches": len(deleted_batches),
                },
            },
        )
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(503, "database_unavailable", "The database is temporarily unavailable")
    return {
        "deleted": {
            "traces": trace_count,
            "runs": run_count,
            "threads": thread_count,
            "feedback": feedback_count,
            "jobs": len(deleted_jobs),
            "batches": len(deleted_batches),
        },
        "project_id": str(pid),
        "deleted_at": iso(now),
    }
