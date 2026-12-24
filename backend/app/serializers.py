"""ORM/SQL rows -> JSON-ready dictionaries matching docs/API.md."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .models import (
    ApiKey,
    Feedback,
    IngestionJob,
    Membership,
    Organization,
    Project,
    Run,
    Thread,
    User,
    Workspace,
)
from .timeutil import ensure_utc, iso, live_or_duration_ms, utcnow

# ---------------------------------------------------------------------------
# Identity / tenancy
# ---------------------------------------------------------------------------


def user_dict(user: User) -> dict[str, Any]:
    return {
        "id": str(user.id),
        "email": user.email,
        "name": user.name,
        "is_instance_admin": bool(user.is_instance_admin),
        "created_at": iso(user.created_at),
        "updated_at": iso(user.updated_at),
    }


def membership_dict(membership: Membership, org: Organization) -> dict[str, Any]:
    return {
        "organization_id": str(org.id),
        "organization_name": org.name,
        "organization_slug": org.slug,
        "role": membership.role,
        "user_id": str(membership.user_id),
    }


def organization_dict(org: Organization) -> dict[str, Any]:
    return {
        "id": str(org.id),
        "name": org.name,
        "slug": org.slug,
        "created_at": iso(org.created_at),
        "updated_at": iso(org.updated_at),
    }


def workspace_dict(ws: Workspace) -> dict[str, Any]:
    return {
        "id": str(ws.id),
        "organization_id": str(ws.organization_id),
        "name": ws.name,
        "slug": ws.slug,
        "created_at": iso(ws.created_at),
    }


def org_member_dict(membership: Membership, user: User) -> dict[str, Any]:
    return {
        "user_id": str(user.id),
        "email": user.email,
        "name": user.name,
        "role": membership.role,
        "joined_at": iso(membership.created_at),
    }


def project_dict(project: Project) -> dict[str, Any]:
    return {
        "id": str(project.id),
        "workspace_id": str(project.workspace_id),
        "name": project.name,
        "slug": project.slug,
        "description": project.description,
        "status": project.status,
        "retention_days": project.retention_days,
        "created_at": iso(project.created_at),
        "updated_at": iso(project.updated_at),
    }


def api_key_dict(key: ApiKey) -> dict[str, Any]:
    return {
        "id": str(key.id),
        "project_id": str(key.project_id),
        "name": key.name,
        "prefix": key.prefix,
        "last4": key.last4,
        "scopes": list(key.scopes or []),
        "status": key.status,
        "rotated_from_id": str(key.rotated_from_id) if key.rotated_from_id else None,
        "created_at": iso(key.created_at),
        "last_used_at": iso(key.last_used_at),
        "revoked_at": iso(key.revoked_at),
    }


def job_dict(job: IngestionJob) -> dict[str, Any]:
    return {
        "id": str(job.id),
        "project_id": str(job.project_id),
        "op": job.op,
        "run_id": job.run_id,
        "trace_id": job.trace_id,
        "event_id": job.event_id,
        "status": job.status,
        "attempts": job.attempts,
        "max_attempts": job.max_attempts,
        "available_at": iso(job.available_at),
        "locked_at": iso(job.locked_at),
        "locked_by": job.locked_by,
        "last_error": job.last_error,
        "created_at": iso(job.created_at),
        "completed_at": iso(job.completed_at),
    }


# ---------------------------------------------------------------------------
# Feedback / runs / threads
# ---------------------------------------------------------------------------


def _score_out(score: float | None) -> int | float | None:
    if score is None:
        return None
    value = float(score)
    if value.is_integer():
        return int(value)
    return value


def feedback_dict(fb: Feedback) -> dict[str, Any]:
    return {
        "id": str(fb.id),
        "project_id": str(fb.project_id),
        "run_id": fb.run_id,
        "trace_id": fb.trace_id,
        "key": fb.key,
        "score": _score_out(fb.score),
        "comment": fb.comment,
        "source": fb.source,
        "created_by_user_id": str(fb.created_by_user_id) if fb.created_by_user_id else None,
        "created_by_label": fb.created_by_label,
        "metadata": fb.metadata_ or {},
        "created_at": iso(fb.created_at),
    }


def run_dict(run: Run, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    terminal = run.status in ("succeeded", "failed", "cancelled", "interrupted")
    return {
        "id": run.id,
        "project_id": str(run.project_id),
        "trace_id": run.trace_id,
        "parent_run_id": run.parent_run_id,
        "thread_id": run.thread_id,
        "name": run.name,
        "run_type": run.run_type,
        "status": run.status,
        "start_time": iso(run.start_time),
        "end_time": iso(run.end_time),
        "duration_ms": live_or_duration_ms(
            run.start_time, run.end_time, terminal=terminal, now=now
        ),
        "inputs": run.inputs,
        "outputs": run.outputs,
        "error": run.error,
        "metadata": run.metadata_ or {},
        "tags": list(run.tags or []),
        "events": list(run.events or []),
        "model": run.model,
        "provider": run.provider,
        "token_usage": dict(run.token_usage or {}),
        "cost_estimate": run.cost_estimate or {},
        "source": run.source,
        "created_at": iso(run.created_at),
        "updated_at": iso(run.updated_at),
    }


def thread_summary_dict(
    *,
    thread_id: str,
    project_id: Any,
    title: str | None,
    metadata: dict[str, Any] | None,
    trace_count: int,
    run_count: int,
    last_activity_at: datetime | None,
    created_at: datetime,
    updated_at: datetime,
    thread_count: int | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": thread_id,
        "project_id": str(project_id),
        "title": title,
        "metadata": metadata or {},
        "trace_count": int(trace_count or 0),
        "run_count": int(run_count or 0),
        "last_activity_at": iso(last_activity_at),
        "created_at": iso(created_at),
        "updated_at": iso(updated_at),
    }
    if thread_count is not None:
        data["thread_count"] = int(thread_count)
    return data


def thread_row_summary(row: Any) -> dict[str, Any]:
    """Build a ThreadSummary from an ORM Thread plus optional counts."""

    m = row
    return thread_summary_dict(
        thread_id=m.id,
        project_id=m.project_id,
        title=m.title,
        metadata=m.metadata_,
        trace_count=getattr(m, "trace_count", 0) or 0,
        run_count=getattr(m, "run_count", 0) or 0,
        last_activity_at=m.last_activity_at,
        created_at=m.created_at,
        updated_at=m.updated_at,
    )
