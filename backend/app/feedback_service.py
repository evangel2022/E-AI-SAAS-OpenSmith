"""Feedback creation (API-key / cookie auth handled by the router)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .access import get_project_access
from .config import Settings
from .errors import ApiError
from .ingestion import lock_project_shared
from .models import ApiKey, Feedback, Project, Run, User
from .redaction import redact_structure, transform_strings, truncate_string
from .schemas import FeedbackIn
from .security import new_uuid
from .serializers import feedback_dict
from .timeutil import utcnow


def resolve_feedback_project(
    db: Session,
    *,
    data: FeedbackIn,
    user: User | None,
    api_key: ApiKey | None,
    api_key_project: Project | None,
) -> Project:
    """Work out which project a feedback submission belongs to and authorise it."""

    if api_key is not None:
        assert api_key_project is not None
        if data.project_id is not None and data.project_id != str(api_key_project.id):
            # Never reveal whether another project exists.
            raise ApiError(404, "project_not_found", "Project not found")
        return api_key_project

    assert user is not None
    if data.project_id is not None:
        project, _role = get_project_access(db, user, data.project_id)
        return project
    # No project_id supplied: resolve via the run across accessible projects.
    from .access import accessible_project_ids

    ids = accessible_project_ids(db, user)
    if not ids:
        raise ApiError(404, "run_not_found", "Run not found")
    run = db.execute(
        select(Run).where(Run.id == data.run_id, Run.project_id.in_(ids)).limit(1)
    ).scalars().first()
    if run is None:
        raise ApiError(404, "run_not_found", "Run not found")
    project = db.get(Project, run.project_id)
    if project is None:  # pragma: no cover - FK guarantees this
        raise ApiError(404, "run_not_found", "Run not found")
    return project


def create_feedback(
    db: Session,
    *,
    data: FeedbackIn,
    project: Project,
    user: User | None,
    api_key: ApiKey | None,
    settings: Settings,
    header_idempotency_key: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Create (or idempotently replay) one feedback row.

    Returns ``(feedback_dict, deduplicated)``.
    """

    # -- source / attribution rules -----------------------------------------
    if api_key is not None:
        if data.source is not None and data.source != "programmatic":
            raise ApiError(
                403,
                "forbidden",
                "API keys may only submit feedback with source 'programmatic'",
            )
        source = "programmatic"
        created_by_user_id: uuid.UUID | None = None
        created_by_label = data.created_by_label or api_key.name
    else:
        assert user is not None
        if data.source == "programmatic":
            raise ApiError(
                403,
                "forbidden",
                "Programmatic feedback must be submitted with a project API key",
            )
        source = data.source or "user"
        created_by_user_id = user.id
        created_by_label = data.created_by_label or user.name

    idem = data.idempotency_key
    if idem is None and header_idempotency_key:
        idem = header_idempotency_key.strip() or None
    if idem is not None and len(idem) > 200:
        raise ApiError(
            422,
            "validation_error",
            "Idempotency key must be at most 200 characters",
            fields={"idempotency_key": "must be at most 200 characters"},
        )

    # Serialise with data deletion (and reject archived projects).
    lock_project_shared(db, project.id)

    # -- idempotent replay ---------------------------------------------------
    if idem is not None:
        existing = db.execute(
            select(Feedback).where(
                Feedback.project_id == project.id,
                Feedback.idempotency_key == idem,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return feedback_dict(existing), True

    run = db.execute(
        select(Run).where(Run.project_id == project.id, Run.id == data.run_id)
    ).scalar_one_or_none()
    if run is None:
        raise ApiError(
            404,
            "run_not_found",
            "Run not found in this project yet; feedback requires a persisted run",
        )

    now = utcnow()
    max_chars = settings.max_string_chars
    extra = settings.redact_key_set
    metadata = transform_strings(redact_structure(dict(data.metadata or {}), extra), max_chars)
    comment = truncate_string(data.comment, max_chars) if data.comment is not None else None
    label = created_by_label
    if label is not None:
        label = label[:120]

    feedback = Feedback(
        id=new_uuid(),
        project_id=project.id,
        run_id=run.id,
        trace_id=run.trace_id,
        key=data.key,
        score=data.score,
        comment=comment,
        source=source,
        created_by_user_id=created_by_user_id,
        created_by_label=label,
        metadata_=metadata,
        idempotency_key=idem,
        created_at=now,
    )
    try:
        db.add(feedback)
        db.commit()
    except IntegrityError:
        db.rollback()
        if idem is not None:
            existing = db.execute(
                select(Feedback).where(
                    Feedback.project_id == project.id,
                    Feedback.idempotency_key == idem,
                )
            ).scalar_one_or_none()
            if existing is not None:
                return feedback_dict(existing), True
        raise ApiError(
            409,
            "conflict",
            "Feedback could not be created due to a concurrent update; retry",
        )
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(
            503,
            "database_unavailable",
            "The database is temporarily unavailable; please retry.",
        )
    return feedback_dict(feedback), False
