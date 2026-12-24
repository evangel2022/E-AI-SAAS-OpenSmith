"""Ingestion request handling: validation, sanitisation, durable enqueue.

Nothing here writes run/trace data synchronously: the HTTP request transaction
only inserts ``ingestion_jobs`` rows (and an ``ingestion_batches`` row for
batch requests).  The worker applies them later.  Payload safety (redaction,
inline media omission, truncation) and per-run payload limits are applied
*before* the job row is written.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from .config import DATA_FORMAT_VERSION, Settings
from .errors import ApiError
from .models import (
    TERMINAL_STATUSES,
    IngestionBatch,
    IngestionJob,
    Project,
)
from .pricing import normalize_usage
from .redaction import (
    largest_payload_field,
    payload_size,
    sanitize_payload_fields,
)
from .schemas import (
    EventIn,
    RunCreateIn,
    RunEndIn,
    RunPatchIn,
    TokenUsageIn,
)
from .security import RUN_ID_RE, new_uuid
from .timeutil import iso, utcnow


# ---------------------------------------------------------------------------
# Error helpers
# ---------------------------------------------------------------------------


class IngestionValidationError(Exception):
    """Field-level validation failure for an ingestion event."""

    def __init__(self, fields: dict[str, str], message: str | None = None) -> None:
        self.fields = fields
        self.message = message or _first_message(fields)
        super().__init__(self.message)


class PayloadTooLargeError(Exception):
    def __init__(self, field: str | None, size: int, limit: int) -> None:
        self.field = field
        self.size = size
        self.limit = limit
        label = field or "event payload"
        self.message = f"{label} exceeds payload limit of {limit} bytes ({size} bytes after redaction/truncation)"
        super().__init__(self.message)


def _first_message(fields: dict[str, str]) -> str:
    if not fields:
        return "Invalid event payload"
    key = next(iter(fields))
    return f"Invalid value for '{key}': {fields[key]}"


def pydantic_error_fields(exc: ValidationError) -> dict[str, str]:
    fields: dict[str, str] = {}
    for item in exc.errors():
        loc = item.get("loc") or ()
        key = ".".join(str(p) for p in loc) or "body"
        msg = item.get("msg") or "Invalid value"
        fields.setdefault(key, msg)
    return fields


# ---------------------------------------------------------------------------
# Payload normalisation (shared with the worker via stored canonical JSON)
# ---------------------------------------------------------------------------


def normalize_event(event: EventIn, *, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    out: dict[str, Any] = {}
    if event.event_id is not None:
        out["event_id"] = event.event_id
    out["name"] = event.name
    out["time"] = iso(event.time or now)
    out["attributes"] = dict(event.attributes or {})
    return out


def dedupe_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop later events whose non-null ``event_id`` was already seen."""

    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for event in events:
        eid = event.get("event_id")
        if eid is not None:
            if eid in seen:
                continue
            seen.add(eid)
        out.append(event)
    return out


def full_token_usage(usage: TokenUsageIn | None) -> dict[str, int]:
    if usage is None:
        return normalize_usage(None)
    raw = usage.model_dump()
    return normalize_usage(raw)


def partial_token_usage(usage: TokenUsageIn | None) -> dict[str, int] | None:
    """For patches/ends: only the fields explicitly supplied (for shallow merge)."""

    if usage is None:
        return None
    out: dict[str, int] = {}
    for field in usage.model_fields_set:
        value = getattr(usage, field)
        if value is None:
            continue
        out[field] = int(value)
    return out or None


def build_create_payload(
    data: RunCreateIn, *, now: datetime | None = None
) -> tuple[dict[str, Any], str, str]:
    now = now or utcnow()
    run_id = data.id or new_uuid().hex
    trace_id = data.trace_id or new_uuid().hex
    start = data.start_time or now
    terminal = data.status in TERMINAL_STATUSES
    if terminal:
        end = data.end_time or start
    else:
        end = None
    events = dedupe_events([normalize_event(e, now=now) for e in data.events])
    payload: dict[str, Any] = {
        "id": run_id,
        "trace_id": trace_id,
        "parent_run_id": data.parent_run_id,
        "thread_id": data.thread_id,
        "name": data.name,
        "run_type": data.run_type,
        "status": data.status,
        "start_time": iso(start),
        "end_time": iso(end),
        "inputs": data.inputs,
        "outputs": data.outputs,
        "error": data.error,
        "metadata": data.metadata,
        "tags": list(data.tags),
        "events": events,
        "model": data.model,
        "provider": data.provider,
        "token_usage": full_token_usage(data.token_usage),
        "source": data.source,
    }
    return payload, run_id, trace_id


def build_patch_payload(
    data: RunPatchIn, *, now: datetime | None = None
) -> dict[str, Any]:
    now = now or utcnow()
    present = data.model_fields_set
    fields: dict[str, Any] = {}

    # Fields that may not be explicitly null in a patch.
    for required_field in ("name", "status", "start_time", "metadata", "tags", "events"):
        if required_field in present and getattr(data, required_field) is None:
            raise IngestionValidationError(
                {required_field: "must not be null"},
                f"'{required_field}' must not be null",
            )

    if "name" in present:
        fields["name"] = data.name
    if "status" in present:
        fields["status"] = data.status
    if "start_time" in present:
        fields["start_time"] = iso(data.start_time)
    if "end_time" in present:
        fields["end_time"] = iso(data.end_time)
    if "inputs" in present:
        fields["inputs"] = data.inputs
    if "outputs" in present:
        fields["outputs"] = data.outputs
    if "error" in present:
        fields["error"] = data.error
    if "metadata" in present:
        fields["metadata"] = data.metadata
    if "tags" in present:
        fields["tags"] = list(data.tags)
    if "events" in present:
        fields["events"] = dedupe_events(
            [normalize_event(e, now=now) for e in (data.events or [])]
        )
    if "model" in present:
        fields["model"] = data.model
    if "provider" in present:
        fields["provider"] = data.provider
    if "token_usage" in present:
        partial = partial_token_usage(data.token_usage)
        if partial is not None:
            fields["token_usage"] = partial
    return fields


def build_end_payload(
    data: RunEndIn, *, now: datetime | None = None
) -> dict[str, Any]:
    now = now or utcnow()
    present = data.model_fields_set
    for required_field in ("metadata", "tags", "events"):
        if required_field in present and getattr(data, required_field) is None:
            raise IngestionValidationError(
                {required_field: "must not be null"},
                f"'{required_field}' must not be null",
            )
    fields: dict[str, Any] = {"status": data.status}
    if "end_time" in present and data.end_time is not None:
        fields["end_time"] = iso(data.end_time)
    if "outputs" in present:
        fields["outputs"] = data.outputs
    if "error" in present:
        fields["error"] = data.error
    if "metadata" in present:
        fields["metadata"] = data.metadata
    if "events" in present:
        fields["events"] = dedupe_events(
            [normalize_event(e, now=now) for e in (data.events or [])]
        )
    if "tags" in present:
        fields["tags"] = list(data.tags)
    if "model" in present:
        fields["model"] = data.model
    if "provider" in present:
        fields["provider"] = data.provider
    if "token_usage" in present:
        partial = partial_token_usage(data.token_usage)
        if partial is not None:
            fields["token_usage"] = partial
    return fields


def sanitize_and_measure(
    fields: dict[str, Any], settings: Settings
) -> dict[str, Any]:
    """Apply redaction/media omission/truncation then enforce the payload limit."""

    sanitized = sanitize_payload_fields(fields, settings)
    limit = settings.max_payload_bytes
    size = payload_size(sanitized)
    if size > limit:
        raise PayloadTooLargeError(largest_payload_field(sanitized), size, limit)
    return sanitized


# ---------------------------------------------------------------------------
# DB enqueue helpers
# ---------------------------------------------------------------------------


def lock_project_shared(db: Session, project_id: uuid.UUID) -> Project:
    """Lock the project row FOR SHARE (serialises with data deletion) and check
    that it still exists and accepts writes."""

    project = db.execute(
        select(Project).where(Project.id == project_id).with_for_update(read=True)
    ).scalar_one_or_none()
    if project is None:
        raise ApiError(404, "project_not_found", "Project not found")
    if project.status != "active":
        raise ApiError(
            409,
            "project_archived",
            "This project is archived and does not accept ingestion writes",
        )
    return project


def _new_job_fields(
    *,
    project_id: uuid.UUID,
    op: str,
    run_id: str,
    trace_id: str | None,
    payload: dict[str, Any],
    event_id: str | None,
    batch_id: uuid.UUID | None,
    settings: Settings,
    now: datetime,
) -> dict[str, Any]:
    return {
        "id": new_uuid(),
        "project_id": project_id,
        "batch_id": batch_id,
        "event_id": event_id,
        "op": op,
        "run_id": run_id,
        "trace_id": trace_id,
        "payload": payload,
        "status": "queued",
        "attempts": 0,
        "max_attempts": int(settings.job_max_attempts),
        "available_at": now,
        "created_at": now,
        "updated_at": now,
    }


def insert_job_dedupe(
    db: Session,
    *,
    project_id: uuid.UUID,
    op: str,
    run_id: str,
    trace_id: str | None,
    payload: dict[str, Any],
    event_id: str | None,
    batch_id: uuid.UUID | None,
    settings: Settings,
    now: datetime,
) -> uuid.UUID:
    """Insert a job; if ``event_id`` already exists in the project return the
    existing job's id instead (dedupe)."""

    values = _new_job_fields(
        project_id=project_id,
        op=op,
        run_id=run_id,
        trace_id=trace_id,
        payload=payload,
        event_id=event_id,
        batch_id=batch_id,
        settings=settings,
        now=now,
    )
    if event_id is None:
        db.add(IngestionJob(**values))
        db.flush()
        return values["id"]

    stmt = (
        pg_insert(IngestionJob)
        .values(**values)
        .on_conflict_do_nothing(
            index_elements=["project_id", "event_id"],
            index_where=text("event_id IS NOT NULL"),
        )
        .returning(IngestionJob.id)
    )
    inserted = db.execute(stmt).scalar_one_or_none()
    if inserted is not None:
        return inserted
    existing = db.execute(
        select(IngestionJob.id).where(
            IngestionJob.project_id == project_id, IngestionJob.event_id == event_id
        )
    ).scalar_one()
    return existing


def _commit_or_503(db: Session) -> None:
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(
            503,
            "enqueue_failed",
            "Ingestion queue is temporarily unavailable; retry the request",
        )


# ---------------------------------------------------------------------------
# Single-run enqueue
# ---------------------------------------------------------------------------


def enqueue_create(db: Session, project_id: uuid.UUID, body: Any, settings: Settings) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ApiError(422, "validation_error", "Request body must be a JSON object", fields={"body": "must be an object"})
    try:
        data = RunCreateIn.model_validate(body)
    except ValidationError as exc:
        fields = pydantic_error_fields(exc)
        raise ApiError(422, "validation_error", _first_message(fields), fields=fields)
    now = utcnow()
    try:
        payload, run_id, trace_id = build_create_payload(data, now=now)
        payload = sanitize_and_measure(payload, settings)
    except IngestionValidationError as exc:
        raise ApiError(422, "validation_error", exc.message, fields=exc.fields)
    except PayloadTooLargeError as exc:
        raise ApiError(
            413,
            "payload_too_large",
            exc.message,
            fields={exc.field: exc.message} if exc.field else None,
        )
    lock_project_shared(db, project_id)
    job_id = insert_job_dedupe(
        db,
        project_id=project_id,
        op="create",
        run_id=run_id,
        trace_id=trace_id,
        payload=payload,
        event_id=None,
        batch_id=None,
        settings=settings,
        now=now,
    )
    _commit_or_503(db)
    return {
        "accepted": True,
        "job_id": str(job_id),
        "run_id": run_id,
        "trace_id": trace_id,
        "status": "accepted",
    }


def enqueue_update(
    db: Session, project_id: uuid.UUID, run_id: str, body: Any, settings: Settings
) -> dict[str, Any]:
    if not RUN_ID_RE.match(run_id):
        raise ApiError(
            422,
            "validation_error",
            "Invalid run_id: must be 8-64 characters from [A-Za-z0-9_-]",
            fields={"run_id": "must be 8-64 characters from [A-Za-z0-9_-]"},
        )
    if not isinstance(body, dict):
        raise ApiError(422, "validation_error", "Request body must be a JSON object", fields={"body": "must be an object"})
    try:
        data = RunPatchIn.model_validate(body)
    except ValidationError as exc:
        fields = pydantic_error_fields(exc)
        raise ApiError(422, "validation_error", _first_message(fields), fields=fields)
    now = utcnow()
    try:
        fields = build_patch_payload(data, now=now)
        payload = sanitize_and_measure(fields, settings)
    except IngestionValidationError as exc:
        raise ApiError(422, "validation_error", exc.message, fields=exc.fields)
    except PayloadTooLargeError as exc:
        raise ApiError(
            413,
            "payload_too_large",
            exc.message,
            fields={exc.field: exc.message} if exc.field else None,
        )
    lock_project_shared(db, project_id)
    job_id = insert_job_dedupe(
        db,
        project_id=project_id,
        op="update",
        run_id=run_id,
        trace_id=None,
        payload=payload,
        event_id=None,
        batch_id=None,
        settings=settings,
        now=now,
    )
    _commit_or_503(db)
    return {"accepted": True, "job_id": str(job_id), "run_id": run_id}


def enqueue_end(
    db: Session, project_id: uuid.UUID, run_id: str, body: Any, settings: Settings
) -> dict[str, Any]:
    if not RUN_ID_RE.match(run_id):
        raise ApiError(
            422,
            "validation_error",
            "Invalid run_id: must be 8-64 characters from [A-Za-z0-9_-]",
            fields={"run_id": "must be 8-64 characters from [A-Za-z0-9_-]"},
        )
    if not isinstance(body, dict):
        raise ApiError(422, "validation_error", "Request body must be a JSON object", fields={"body": "must be an object"})
    try:
        data = RunEndIn.model_validate(body)
    except ValidationError as exc:
        fields = pydantic_error_fields(exc)
        raise ApiError(422, "validation_error", _first_message(fields), fields=fields)
    now = utcnow()
    try:
        fields = build_end_payload(data, now=now)
        payload = sanitize_and_measure(fields, settings)
    except IngestionValidationError as exc:
        raise ApiError(422, "validation_error", exc.message, fields=exc.fields)
    except PayloadTooLargeError as exc:
        raise ApiError(
            413,
            "payload_too_large",
            exc.message,
            fields={exc.field: exc.message} if exc.field else None,
        )
    lock_project_shared(db, project_id)
    job_id = insert_job_dedupe(
        db,
        project_id=project_id,
        op="end",
        run_id=run_id,
        trace_id=None,
        payload=payload,
        event_id=None,
        batch_id=None,
        settings=settings,
        now=now,
    )
    _commit_or_503(db)
    return {"accepted": True, "job_id": str(job_id), "run_id": run_id}


# ---------------------------------------------------------------------------
# Batch ingestion
# ---------------------------------------------------------------------------


def _reject(
    index: int,
    *,
    code: str,
    message: str,
    field: str | None = None,
    event_id: str | None = None,
    op: str | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if field:
        err["field"] = field
    item: dict[str, Any] = {"index": index}
    if event_id is not None:
        item["event_id"] = event_id
    if op is not None:
        item["op"] = op
    if run_id is not None:
        item["run_id"] = run_id
    item["error"] = err
    return item


def _process_batch_event(
    db: Session,
    *,
    project_id: uuid.UUID,
    batch_id: uuid.UUID,
    index: int,
    event: Any,
    settings: Settings,
    now: datetime,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Validate + sanitise one batch event and enqueue its job.

    Returns ``(accepted_item, rejected_item)`` — exactly one is non-None.
    """

    if not isinstance(event, dict):
        return None, _reject(index, code="validation_error", message="event must be a JSON object", field="event")

    raw_event_id = event.get("event_id")
    event_id: str | None = None
    event_id_valid = False
    if raw_event_id is not None:
        if isinstance(raw_event_id, str) and 1 <= len(raw_event_id) <= 200:
            event_id = raw_event_id
            event_id_valid = True
        else:
            return None, _reject(
                index,
                code="validation_error",
                message="event_id must be a string of 1-200 characters",
                field="event_id",
                op=event.get("op") if isinstance(event.get("op"), str) else None,
            )

    raw_op = event.get("op")
    op_hint = raw_op if isinstance(raw_op, str) else None
    if raw_op not in ("create", "update", "end"):
        return None, _reject(
            index,
            code="validation_error",
            message="op must be one of 'create', 'update', 'end'",
            field="op",
            event_id=event_id if event_id_valid else None,
            op=op_hint,
        )
    op = raw_op

    raw_run_id = event.get("run_id")
    run_id_hint: str | None = None
    if op in ("update", "end"):
        if not isinstance(raw_run_id, str) or not RUN_ID_RE.match(raw_run_id):
            return None, _reject(
                index,
                code="validation_error",
                message="run_id must be 8-64 characters from [A-Za-z0-9_-]",
                field="run_id",
                event_id=event_id if event_id_valid else None,
                op=op_hint,
            )
        run_id_hint = raw_run_id

    payload: dict[str, Any] | None = None
    run_id: str = run_id_hint or ""
    trace_id: str | None = None
    try:
        if op == "create":
            run_obj = event.get("run")
            if not isinstance(run_obj, dict):
                raise IngestionValidationError(
                    {"run": "must be an object"}, "create event requires a 'run' object"
                )
            # Echo the client-supplied run id on rejected items when it is valid.
            supplied_id = run_obj.get("id")
            if isinstance(supplied_id, str) and RUN_ID_RE.match(supplied_id):
                run_id_hint = supplied_id
            try:
                data = RunCreateIn.model_validate(run_obj)
            except ValidationError as exc:
                fields = pydantic_error_fields(exc)
                raise IngestionValidationError(fields)
            payload, run_id, trace_id = build_create_payload(data, now=now)
            run_id_hint = run_id
        elif op == "update":
            patch_obj = event.get("patch")
            if not isinstance(patch_obj, dict):
                raise IngestionValidationError(
                    {"patch": "must be an object"}, "update event requires a 'patch' object"
                )
            try:
                patch = RunPatchIn.model_validate(patch_obj)
            except ValidationError as exc:
                fields = pydantic_error_fields(exc)
                raise IngestionValidationError(fields)
            payload = build_patch_payload(patch, now=now)
        else:
            end_obj = event.get("end", {})
            if end_obj is None:
                end_obj = {}
            if not isinstance(end_obj, dict):
                raise IngestionValidationError(
                    {"end": "must be an object"}, "end event 'end' must be an object"
                )
            try:
                end = RunEndIn.model_validate(end_obj)
            except ValidationError as exc:
                fields = pydantic_error_fields(exc)
                raise IngestionValidationError(fields)
            payload = build_end_payload(end, now=now)
        payload = sanitize_and_measure(payload, settings)
    except IngestionValidationError as exc:
        field = next(iter(exc.fields)) if exc.fields else None
        return None, _reject(
            index,
            code="validation_error",
            message=exc.message,
            field=field,
            event_id=event_id if event_id_valid else None,
            op=op_hint,
            run_id=run_id_hint,
        )
    except PayloadTooLargeError as exc:
        return None, _reject(
            index,
            code="payload_too_large",
            message=exc.message,
            field=exc.field,
            event_id=event_id if event_id_valid else None,
            op=op_hint,
            run_id=run_id_hint,
        )

    assert payload is not None
    effective_event_id = event_id or new_uuid().hex
    job_id = insert_job_dedupe(
        db,
        project_id=project_id,
        op=op,
        run_id=run_id,
        trace_id=trace_id,
        payload=payload,
        event_id=effective_event_id,
        batch_id=batch_id,
        settings=settings,
        now=now,
    )
    return (
        {
            "index": index,
            "event_id": effective_event_id,
            "op": op,
            "run_id": run_id,
            "job_id": str(job_id),
        },
        None,
    )


def enqueue_batch(
    db: Session, project_id: uuid.UUID, body: Any, settings: Settings
) -> dict[str, Any]:
    """Validate a batch envelope, enqueue accepted events, record the response.

    Returns the 202 response body.  Replays return the stored response with
    ``replayed: true`` and enqueue no new work.
    """

    if not isinstance(body, dict):
        raise ApiError(
            400, "validation_error", "Batch body must be a JSON object", fields={"body": "must be an object"}
        )
    version = body.get("data_format_version")
    if version != DATA_FORMAT_VERSION:
        raise ApiError(
            400,
            "unsupported_data_format_version",
            f"Unsupported data_format_version {version!r}; this server accepts '{DATA_FORMAT_VERSION}'",
            fields={"data_format_version": f"must be '{DATA_FORMAT_VERSION}'"},
        )
    events = body.get("events")
    if not isinstance(events, list):
        raise ApiError(
            400,
            "validation_error",
            "'events' must be an array",
            fields={"events": "must be an array"},
        )
    if len(events) > settings.max_batch_events:
        raise ApiError(
            400,
            "too_many_events",
            f"Batch contains {len(events)} events; the maximum is {settings.max_batch_events}",
            fields={"events": f"at most {settings.max_batch_events} events"},
        )
    raw_batch_id = body.get("batch_id")
    if raw_batch_id is None:
        batch_id = new_uuid()
    else:
        try:
            batch_id = uuid.UUID(str(raw_batch_id))
        except (ValueError, TypeError, AttributeError):
            raise ApiError(
                422,
                "validation_error",
                "batch_id must be a valid UUID",
                fields={"batch_id": "must be a valid UUID"},
            )

    now = utcnow()
    lock_project_shared(db, project_id)

    existing = db.execute(
        select(IngestionBatch).where(
            IngestionBatch.project_id == project_id,
            IngestionBatch.batch_id == batch_id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        response = dict(existing.response or {})
        response["replayed"] = True
        return response

    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    try:
        for index, event in enumerate(events):
            acc, rej = _process_batch_event(
                db,
                project_id=project_id,
                batch_id=batch_id,
                index=index,
                event=event,
                settings=settings,
                now=now,
            )
            if acc is not None:
                accepted.append(acc)
            if rej is not None:
                rejected.append(rej)

        response: dict[str, Any] = {
            "data_format_version": DATA_FORMAT_VERSION,
            "batch_id": str(batch_id),
            "replayed": False,
            "accepted": accepted,
            "rejected": rejected,
        }
        db.add(
            IngestionBatch(
                id=new_uuid(),
                project_id=project_id,
                batch_id=batch_id,
                data_format_version=DATA_FORMAT_VERSION,
                response=response,
                created_at=now,
            )
        )
        db.commit()
    except IntegrityError:
        # Concurrent replay of the same batch_id won the race; return its
        # stored response (our job inserts are rolled back by the rollback).
        db.rollback()
        existing = db.execute(
            select(IngestionBatch).where(
                IngestionBatch.project_id == project_id,
                IngestionBatch.batch_id == batch_id,
            )
        ).scalar_one_or_none()
        if existing is None:
            raise ApiError(
                503,
                "enqueue_failed",
                "Ingestion queue is temporarily unavailable; retry the request",
            )
        replay = dict(existing.response or {})
        replay["replayed"] = True
        return replay
    except SQLAlchemyError:
        db.rollback()
        raise ApiError(
            503,
            "enqueue_failed",
            "Ingestion queue is temporarily unavailable; retry the request",
        )
    return response
