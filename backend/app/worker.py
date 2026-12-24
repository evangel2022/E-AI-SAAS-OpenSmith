"""Durable ingestion worker.

Run as::

    python -m app.worker            # long-running worker (API + worker share image)
    python -m app.worker --check    # exit 0 iff a fresh worker heartbeat exists
    python -m app.worker --once     # process currently-due jobs + maintenance, exit

Reliability model
-----------------
* Jobs live in ``ingestion_jobs``.  Claiming uses ``SELECT ... FOR UPDATE SKIP
  LOCKED`` and increments ``attempts`` in a committed transaction before any
  work starts, so a crashed worker's job is recovered after the lease
  (``locked_at``) expires.
* A job is processed in one transaction: run mutation + trace recomputation +
  job marked ``succeeded`` (payload cleared).  Exactly-once effect at row level.
* Transient failures (missing run for update/end, DB errors) are retried with
  bounded exponential backoff; permanent failures and exhausted attempts move
  to ``dead_letter`` with ``last_error`` and the payload is cleared.
* Parent links are logical, so out-of-order parent/child arrivals are
  resolved by recomputing the trace aggregate from all runs after each change.
* A maintenance pass marks stale non-terminal runs as ``interrupted``, applies
  per-project retention, and purges old succeeded/dead-letter jobs and batches.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .config import APP_VERSION, Settings, get_settings
from .db import SessionLocal, engine
from .ingestion import dedupe_events
from .models import (
    TERMINAL_STATUSES,
    IngestionBatch,
    IngestionJob,
    Run,
    Thread,
    Trace,
    WorkerHeartbeat,
)
from .pricing import estimate_run_cost, normalize_usage
from .security import RUN_ID_RE, TRACE_ID_RE
from .timeutil import iso, parse_iso, utcnow
from .wait import wait_for_database

logger = logging.getLogger("opensmith.worker")

NON_TERMINAL = ("pending", "running")


# ---------------------------------------------------------------------------
# Job errors
# ---------------------------------------------------------------------------


class MissingRunError(Exception):
    """The run referenced by an update/end has not been persisted yet."""


class PermanentJobError(Exception):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


# ---------------------------------------------------------------------------
# Small value helpers
# ---------------------------------------------------------------------------


def backoff_seconds(attempts: int, settings: Settings) -> float:
    """Bounded exponential backoff: base * 2^(attempts-1), capped, no jitter."""

    base = max(0.0, float(settings.job_backoff_base_seconds))
    cap = max(0.0, float(settings.job_backoff_max_seconds))
    if base <= 0:
        return 0.0
    delay = base * (2 ** max(0, int(attempts) - 1))
    return float(min(delay, cap)) if cap > 0 else float(delay)


def merge_token_usage(base: Any, partial: Any) -> dict[str, int]:
    merged = normalize_usage(base)
    if isinstance(partial, dict):
        for key in ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens"):
            if key in partial and partial[key] is not None:
                merged[key] = max(0, int(partial[key]))
        if "total_tokens" in partial and partial["total_tokens"] is not None:
            merged["total_tokens"] = max(0, int(partial["total_tokens"]))
        else:
            merged["total_tokens"] = merged["input_tokens"] + merged["output_tokens"]
    return merged


def _append_events(existing: list[dict[str, Any]] | None, incoming: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    current = list(existing or [])
    if not incoming:
        return current
    seen = {ev.get("event_id") for ev in current if isinstance(ev, dict) and ev.get("event_id") is not None}
    additions: list[dict[str, Any]] = []
    for ev in incoming:
        if not isinstance(ev, dict):
            continue
        eid = ev.get("event_id")
        if eid is not None:
            if eid in seen:
                continue
            seen.add(eid)
        additions.append(ev)
    return current + dedupe_events(additions)


def _parse_payload_time(value: Any, *, field: str) -> datetime | None:
    if value is None:
        return None
    try:
        return parse_iso(value)
    except (ValueError, TypeError):
        raise PermanentJobError("validation_error", f"invalid timestamp in payload field '{field}'")


def _estimate_cost(run: Run, now: datetime) -> dict[str, Any]:
    return estimate_run_cost(
        run.model, run.provider, run.token_usage, now=now
    )


# ---------------------------------------------------------------------------
# Thread / trace maintenance within a mutation transaction
# ---------------------------------------------------------------------------


def _upsert_thread(
    db: Session,
    *,
    project_id: uuid.UUID,
    thread_id: str,
    title: str | None,
    activity: datetime | None,
    now: datetime,
) -> None:
    insert_stmt = pg_insert(Thread).values(
        project_id=project_id,
        id=thread_id,
        title=title,
        metadata={},
        last_activity_at=activity,
        created_at=now,
        updated_at=now,
    )
    excluded = insert_stmt.excluded
    stmt = insert_stmt.on_conflict_do_update(
        index_elements=["project_id", "id"],
        set_={
            "title": func.coalesce(Thread.title, excluded.title),
            "last_activity_at": func.greatest(
                func.coalesce(Thread.last_activity_at, excluded.last_activity_at),
                excluded.last_activity_at,
            ),
            "updated_at": now,
        },
    )
    db.execute(stmt)


def _touch_thread(
    db: Session,
    *,
    project_id: uuid.UUID,
    thread_id: str,
    activity: datetime | None,
    now: datetime,
) -> None:
    """Advance a thread's last_activity_at (called on run mutations)."""

    if not thread_id:
        return
    _upsert_thread(
        db,
        project_id=project_id,
        thread_id=thread_id,
        title=None,
        activity=activity or now,
        now=now,
    )


def recompute_trace(
    db: Session, project_id: uuid.UUID, trace_id: str, now: datetime
) -> Trace | None:
    """Recompute the trace aggregate from all persisted runs of the trace."""

    runs = (
        db.execute(
            select(Run)
            .where(Run.project_id == project_id, Run.trace_id == trace_id)
            .order_by(Run.start_time.asc(), Run.created_at.asc(), Run.id.asc())
        )
        .scalars()
        .all()
    )
    trace = db.execute(
        select(Trace)
        .where(Trace.project_id == project_id, Trace.id == trace_id)
        .with_for_update()
    ).scalar_one_or_none()

    if not runs:
        if trace is not None:
            db.delete(trace)
            db.flush()
        return None

    all_terminal = all(run.status in TERMINAL_STATUSES for run in runs)
    start_time = min(run.start_time for run in runs)
    ends = [run.end_time for run in runs if run.end_time is not None]
    end_time = max(ends) if (all_terminal and ends) else None

    root = next((run for run in runs if run.parent_run_id is None), None)
    root_run_id = root.id if root is not None else None
    name = root.name if root is not None else "Untitled trace"

    statuses = {run.status for run in runs}
    if any(status in NON_TERMINAL for status in statuses):
        status = "running"
    elif "failed" in statuses:
        status = "failed"
    elif "interrupted" in statuses:
        status = "interrupted"
    elif "cancelled" in statuses:
        status = "cancelled"
    else:
        status = "succeeded"

    tags: list[str] = []
    seen_tags: set[str] = set()
    for run in runs:
        for tag in run.tags or []:
            if isinstance(tag, str) and tag not in seen_tags:
                seen_tags.add(tag)
                tags.append(tag)

    thread_id = next((run.thread_id for run in runs if run.thread_id), None)
    if thread_id:
        # Runs that did not report a thread themselves (e.g. OTLP child spans
        # when only the root carries session.id) still belong to the trace's
        # thread; keep the thread's activity fresh with the trace's latest end.
        _touch_thread(
            db,
            project_id=project_id,
            thread_id=thread_id,
            activity=end_time or start_time,
            now=now,
        )
    models = sorted({run.model for run in runs if run.model})
    sources = sorted({run.source for run in runs if run.source})
    run_types = sorted({run.run_type for run in runs if run.run_type})
    metadata = {
        "root_run_name": root.name if root is not None else None,
        "models": models,
        "sources": sources,
        "run_types": run_types,
    }

    if trace is None:
        trace = Trace(
            project_id=project_id,
            id=trace_id,
            start_time=start_time,
            end_time=end_time,
            root_run_id=root_run_id,
            name=name,
            status=status,
            thread_id=thread_id,
            tags=tags,
            metadata_=metadata,
            created_at=now,
            updated_at=now,
        )
        db.add(trace)
    else:
        trace.start_time = start_time
        trace.end_time = end_time
        trace.root_run_id = root_run_id
        trace.name = name
        trace.status = status
        trace.thread_id = thread_id
        trace.tags = tags
        trace.metadata_ = metadata
        trace.updated_at = now
    db.flush()
    return trace


# ---------------------------------------------------------------------------
# Applying mutations
# ---------------------------------------------------------------------------


def _validate_create_payload(payload: Any, now: datetime) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise PermanentJobError("validation_error", "create payload is not an object")
    run_id = payload.get("id")
    trace_id = payload.get("trace_id")
    if not isinstance(run_id, str) or not RUN_ID_RE.match(run_id):
        raise PermanentJobError("validation_error", "create payload has invalid run id")
    if not isinstance(trace_id, str) or not TRACE_ID_RE.match(trace_id):
        raise PermanentJobError("validation_error", "create payload has invalid trace_id")
    name = payload.get("name")
    if not isinstance(name, str) or not name.strip():
        raise PermanentJobError("validation_error", "create payload has invalid name")
    run_type = payload.get("run_type")
    status = payload.get("status")
    if run_type not in ("llm", "tool", "agent", "chain", "retriever", "embedding", "reranker", "custom"):
        raise PermanentJobError("validation_error", "create payload has invalid run_type")
    if status not in ("pending", "running", "succeeded", "failed", "cancelled", "interrupted"):
        raise PermanentJobError("validation_error", "create payload has invalid status")
    return payload


def apply_create(
    db: Session, project_id: uuid.UUID, payload: Any, now: datetime, *, seq: int = 0
) -> str:
    payload = _validate_create_payload(payload, now)
    run_id: str = payload["id"]
    trace_id: str = payload["trace_id"]

    existing = db.execute(
        select(Run)
        .where(Run.project_id == project_id, Run.id == run_id)
        .with_for_update()
    ).scalar_one_or_none()
    if existing is not None:
        if existing.trace_id != trace_id:
            raise PermanentJobError(
                "run_conflict",
                f"run '{run_id}' already exists in trace '{existing.trace_id}'; "
                f"conflicting create for trace '{trace_id}' ignored (first write wins)",
            )
        # Idempotent duplicate create: first write wins, no changes.
        return existing.trace_id

    start_time = _parse_payload_time(payload.get("start_time"), field="start_time") or now
    status = payload["status"]
    terminal = status in TERMINAL_STATUSES
    end_time = _parse_payload_time(payload.get("end_time"), field="end_time")
    if terminal and end_time is None:
        end_time = start_time
    if not terminal:
        end_time = None

    thread_id = payload.get("thread_id") or None
    if thread_id:
        _upsert_thread(
            db,
            project_id=project_id,
            thread_id=thread_id,
            title=payload["name"],
            activity=end_time or start_time,
            now=now,
        )

    # Ensure the parent trace row exists before inserting the run (composite FK).
    db.execute(
        pg_insert(Trace)
        .values(
            project_id=project_id,
            id=trace_id,
            start_time=start_time,
            name=payload["name"],
            status="running",
            root_run_id=None,
            thread_id=None,
            tags=[],
            metadata={},
            created_at=now,
            updated_at=now,
        )
        .on_conflict_do_nothing(index_elements=["project_id", "id"])
    )

    token_usage = normalize_usage(payload.get("token_usage"))
    run = Run(
        project_id=project_id,
        id=run_id,
        trace_id=trace_id,
        parent_run_id=payload.get("parent_run_id") or None,
        thread_id=thread_id,
        name=payload["name"],
        run_type=payload["run_type"],
        status=status,
        start_time=start_time,
        end_time=end_time,
        inputs=payload.get("inputs", {}),
        outputs=payload.get("outputs", {}),
        error=payload.get("error"),
        metadata_=payload.get("metadata") or {},
        tags=list(payload.get("tags") or []),
        events=list(payload.get("events") or []),
        model=payload.get("model") or None,
        provider=payload.get("provider") or None,
        token_usage=token_usage,
        cost_estimate=estimate_run_cost(
            payload.get("model") or None,
            payload.get("provider") or None,
            token_usage,
            now=now,
        ),
        source=payload.get("source") or "sdk",
        # 0 = created only: updates/ends enqueued *before* this create (lower
        # seq) are allowed to apply afterwards, in their enqueue order.
        last_job_seq=0,
        created_at=now,
        updated_at=now,
    )
    db.add(run)
    db.flush()
    return trace_id


def _stale_merge(run: Run, patch: dict[str, Any]) -> None:
    """Apply only the harmless parts of a *stale* (lower-seq) job.

    A stale job must never overwrite values written by a newer job (outputs,
    inputs, name, tags, model, status, end_time, ...).  It may still fill
    missing metadata / token-usage fields and append new events (deduped by
    ``event_id``) so early data is not lost.
    """

    if isinstance(patch.get("metadata"), dict):
        meta = dict(run.metadata_ or {})
        for key, value in patch["metadata"].items():
            meta.setdefault(key, value)
        run.metadata_ = meta
    if isinstance(patch.get("token_usage"), dict):
        current = normalize_usage(run.token_usage)
        partial = patch["token_usage"]
        for key in ("input_tokens", "output_tokens", "cached_tokens", "reasoning_tokens"):
            if (
                key in partial
                and partial[key] is not None
                and current.get(key, 0) == 0
            ):
                current[key] = max(0, int(partial[key]))
        if (
            "total_tokens" in partial
            and partial["total_tokens"] is not None
            and current.get("total_tokens", 0) == 0
        ):
            current["total_tokens"] = max(0, int(partial["total_tokens"]))
        if current.get("total_tokens", 0) == 0:
            current["total_tokens"] = current["input_tokens"] + current["output_tokens"]
        run.token_usage = current
    if "events" in patch:
        run.events = _append_events(run.events, patch["events"])


def _apply_data_fields(run: Run, patch: dict[str, Any], *, include_name: bool) -> None:
    """Apply non-status data fields shared by update and end."""

    if include_name and "name" in patch and patch["name"] is not None:
        run.name = patch["name"]
    if "inputs" in patch:
        run.inputs = patch["inputs"]
    if "outputs" in patch:
        run.outputs = patch["outputs"]
    if "error" in patch:
        run.error = patch["error"]
    if "metadata" in patch and isinstance(patch["metadata"], dict):
        run.metadata_ = {**(run.metadata_ or {}), **patch["metadata"]}
    if "tags" in patch:
        run.tags = list(patch["tags"] or [])
    if "events" in patch:
        run.events = _append_events(run.events, patch["events"])
    if "model" in patch:
        run.model = patch["model"] or None
    if "provider" in patch:
        run.provider = patch["provider"] or None
    if "token_usage" in patch and isinstance(patch["token_usage"], dict):
        run.token_usage = merge_token_usage(run.token_usage, patch["token_usage"])


def apply_update(
    db: Session,
    project_id: uuid.UUID,
    run_id: str,
    patch: Any,
    now: datetime,
    *,
    seq: int = 0,
) -> str:
    if not isinstance(patch, dict):
        raise PermanentJobError("validation_error", "update payload is not an object")
    run = db.execute(
        select(Run)
        .where(Run.project_id == project_id, Run.id == run_id)
        .with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise MissingRunError(f"run '{run_id}' is not persisted yet")

    last_seq = int(run.last_job_seq or 0)
    if seq == last_seq:
        # Same job already applied (duplicate delivery): no-op.
        return run.trace_id
    if seq < last_seq:
        # Stale: a newer enqueued job has already written this run.  Never
        # overwrite it (even a status transition — stale pre-terminal updates
        # are simply ignored, not treated as invalid transitions).
        _stale_merge(run, patch)
        run.updated_at = now
        run.cost_estimate = _estimate_cost(run, now)
        if run.thread_id:
            _touch_thread(
                db,
                project_id=project_id,
                thread_id=run.thread_id,
                activity=run.end_time or run.start_time,
                now=now,
            )
        db.flush()
        return run.trace_id

    terminal = run.status in TERMINAL_STATUSES
    requested_status = patch.get("status")

    if terminal:
        if requested_status is not None and requested_status not in TERMINAL_STATUSES:
            raise PermanentJobError(
                "invalid_transition",
                f"run '{run_id}' is already terminal ({run.status}); cannot move to '{requested_status}'",
            )
        # First terminal status / end_time wins.  Non-status data updates are
        # still applied so late partial outputs / metadata / usage are kept.
        _apply_data_fields(run, patch, include_name=False)
        run.last_job_seq = seq
        run.updated_at = now
        run.cost_estimate = _estimate_cost(run, now)
        activity = run.end_time or run.start_time
        if run.thread_id:
            _touch_thread(db, project_id=project_id, thread_id=run.thread_id, activity=activity, now=now)
        db.flush()
        return run.trace_id

    # Non-terminal run: apply everything, including a possible transition to
    # a terminal state.
    if "name" in patch and patch["name"] is not None:
        run.name = patch["name"]
    if "start_time" in patch and patch["start_time"] is not None:
        run.start_time = _parse_payload_time(patch["start_time"], field="start_time") or run.start_time

    target_status = requested_status if requested_status is not None else run.status
    if target_status in TERMINAL_STATUSES:
        if "end_time" in patch and patch["end_time"] is not None:
            run.end_time = _parse_payload_time(patch["end_time"], field="end_time")
        elif run.end_time is None:
            run.end_time = now
        run.status = target_status
    else:
        run.status = target_status
        if "end_time" in patch:
            run.end_time = _parse_payload_time(patch["end_time"], field="end_time")

    _apply_data_fields(run, patch, include_name=False)
    run.last_job_seq = seq
    run.updated_at = now
    run.cost_estimate = _estimate_cost(run, now)
    activity = run.end_time or run.start_time
    if run.thread_id:
        _touch_thread(db, project_id=project_id, thread_id=run.thread_id, activity=activity, now=now)
    db.flush()
    return run.trace_id


def apply_end(
    db: Session,
    project_id: uuid.UUID,
    run_id: str,
    payload: Any,
    now: datetime,
    *,
    seq: int = 0,
) -> str:
    if not isinstance(payload, dict):
        raise PermanentJobError("validation_error", "end payload is not an object")
    requested_status = payload.get("status", "succeeded")
    if requested_status not in TERMINAL_STATUSES:
        raise PermanentJobError(
            "validation_error",
            f"end payload status must be terminal, got '{requested_status}'",
        )
    run = db.execute(
        select(Run)
        .where(Run.project_id == project_id, Run.id == run_id)
        .with_for_update()
    ).scalar_one_or_none()
    if run is None:
        raise MissingRunError(f"run '{run_id}' is not persisted yet")

    last_seq = int(run.last_job_seq or 0)
    if seq == last_seq:
        return run.trace_id
    if seq < last_seq:
        # Stale end (a newer end/update was already applied): never overwrite
        # status/outputs/tags/model; only fill missing metadata/token fields
        # and append new events.
        _stale_merge(run, payload)
        run.updated_at = now
        run.cost_estimate = _estimate_cost(run, now)
        if run.thread_id:
            _touch_thread(
                db,
                project_id=project_id,
                thread_id=run.thread_id,
                activity=run.end_time or run.start_time,
                now=now,
            )
        db.flush()
        return run.trace_id

    terminal = run.status in TERMINAL_STATUSES
    if terminal:
        # First terminal state wins; late data fields are merged idempotently.
        _apply_data_fields(run, payload, include_name=False)
        run.last_job_seq = seq
        run.updated_at = now
        run.cost_estimate = _estimate_cost(run, now)
        activity = run.end_time or run.start_time
        if run.thread_id:
            _touch_thread(db, project_id=project_id, thread_id=run.thread_id, activity=activity, now=now)
        db.flush()
        return run.trace_id

    run.status = requested_status
    explicit_end = _parse_payload_time(payload.get("end_time"), field="end_time")
    run.end_time = explicit_end or now
    _apply_data_fields(run, payload, include_name=False)
    run.last_job_seq = seq
    run.updated_at = now
    run.cost_estimate = _estimate_cost(run, now)
    activity = run.end_time or run.start_time
    if run.thread_id:
        _touch_thread(db, project_id=project_id, thread_id=run.thread_id, activity=activity, now=now)
    db.flush()
    return run.trace_id


# ---------------------------------------------------------------------------
# Claiming jobs
# ---------------------------------------------------------------------------


def claim_jobs(
    db: Session,
    settings: Settings,
    worker_id: str,
    *,
    limit: int | None = None,
    now: datetime | None = None,
) -> list[IngestionJob]:
    """Claim up to ``limit`` due jobs with FOR UPDATE SKIP LOCKED.

    Also dead-letters processing jobs whose lease expired after exhausting
    their attempts, and reclaims still-retryable jobs whose lease expired.
    """

    now = now or utcnow()
    limit = limit or max(1, min(8, int(settings.worker_concurrency)))
    lease_cutoff = now - timedelta(seconds=int(settings.job_lease_seconds))

    # 1) Processing jobs whose lease expired and which have no attempts left.
    db.execute(
        text(
            "UPDATE ingestion_jobs "
            "SET status = 'dead_letter', completed_at = :now, updated_at = :now, "
            "    locked_at = NULL, locked_by = NULL, payload = '{}'::jsonb, "
            "    last_error = COALESCE(NULLIF(last_error, ''), 'lease expired') "
            "                 || ' (lease expired; max attempts reached)' "
            "WHERE status = 'processing' AND locked_at IS NOT NULL "
            "  AND locked_at <= :cutoff AND attempts >= max_attempts"
        ),
        {"now": now, "cutoff": lease_cutoff},
    )

    # 2) Select due jobs (queued and ready, or processing with an expired lease).
    ids = (
        db.execute(
            text(
                "SELECT id FROM ingestion_jobs "
                "WHERE (status = 'queued' AND available_at <= :now) "
                "   OR (status = 'processing' AND locked_at IS NOT NULL AND locked_at <= :cutoff) "
                "ORDER BY available_at ASC, seq ASC "
                "LIMIT :limit FOR UPDATE SKIP LOCKED"
            ),
            {"now": now, "cutoff": lease_cutoff, "limit": limit},
        )
        .scalars()
        .all()
    )
    if not ids:
        db.commit()
        return []

    claimed = (
        db.execute(
            update(IngestionJob)
            .where(IngestionJob.id.in_(ids))
            .values(
                status="processing",
                locked_at=now,
                locked_by=worker_id,
                attempts=IngestionJob.attempts + 1,
                updated_at=now,
            )
            .returning(IngestionJob)
        )
        .scalars()
        .all()
    )
    db.commit()
    claimed.sort(key=lambda j: (j.available_at, j.seq))
    return list(claimed)


# ---------------------------------------------------------------------------
# Recording failures / retries
# ---------------------------------------------------------------------------


def _record_failure(
    job_id: uuid.UUID,
    settings: Settings,
    now: datetime,
    *,
    code: str,
    message: str,
    permanent: bool,
) -> str:
    """Persist a failure outcome.  Returns ``retry`` | ``dead_letter`` | ``skipped``."""

    db = SessionLocal()
    try:
        job = db.execute(
            select(IngestionJob).where(IngestionJob.id == job_id).with_for_update()
        ).scalar_one_or_none()
        if job is None or job.status != "processing":
            return "skipped"
        error_text = f"{code}: {message}"[:2000]
        job.last_error = error_text
        job.updated_at = now
        if permanent or job.attempts >= job.max_attempts:
            job.status = "dead_letter"
            job.completed_at = now
            job.payload = {}
            job.locked_at = None
            job.locked_by = None
            db.commit()
            logger.warning(
                "job dead_letter job_id=%s run_id=%s op=%s attempts=%s error=%s",
                job.id,
                job.run_id,
                job.op,
                job.attempts,
                error_text[:300],
            )
            return "dead_letter"
        delay = backoff_seconds(job.attempts, settings)
        job.status = "queued"
        job.available_at = now + timedelta(seconds=delay)
        job.locked_at = None
        job.locked_by = None
        db.commit()
        logger.info(
            "job retry job_id=%s run_id=%s op=%s attempts=%s/%s delay=%.3fs error=%s",
            job.id,
            job.run_id,
            job.op,
            job.attempts,
            job.max_attempts,
            delay,
            error_text[:300],
        )
        return "retry"
    except Exception as exc:  # noqa: BLE001 - best effort; lease recovery will handle it
        db.rollback()
        logger.error(
            "failed to record job failure job_id=%s: %s", job_id, type(exc).__name__
        )
        return "retry"
    finally:
        db.close()


def process_job(
    settings: Settings,
    job_id: uuid.UUID,
    worker_id: str,
    *,
    now: datetime | None = None,
) -> str:
    """Process one claimed job.  Returns ``succeeded`` | ``retry`` | ``dead_letter`` | ``skipped``."""

    now = now or utcnow()
    db = SessionLocal()
    try:
        job = db.execute(
            select(IngestionJob).where(IngestionJob.id == job_id).with_for_update()
        ).scalar_one_or_none()
        if job is None:
            return "skipped"
        if job.status != "processing" or job.locked_by != worker_id:
            return "skipped"
        project_id = job.project_id
        run_id = job.run_id
        op = job.op
        seq = int(job.seq)
        payload = job.payload or {}
        try:
            if op == "create":
                trace_id = apply_create(db, project_id, payload, now, seq=seq)
            elif op == "update":
                trace_id = apply_update(db, project_id, run_id, payload, now, seq=seq)
            elif op == "end":
                trace_id = apply_end(db, project_id, run_id, payload, now, seq=seq)
            else:
                raise PermanentJobError("validation_error", f"unknown job op '{op}'")
            recompute_trace(db, project_id, trace_id, now)
            job = db.execute(
                select(IngestionJob).where(IngestionJob.id == job_id).with_for_update()
            ).scalar_one()
            job.status = "succeeded"
            job.payload = {}
            job.last_error = None
            job.completed_at = now
            job.updated_at = now
            job.trace_id = trace_id
            job.locked_at = None
            job.locked_by = None
            db.commit()
            logger.debug(
                "job succeeded job_id=%s run_id=%s op=%s attempts=%s",
                job_id,
                run_id,
                op,
                job.attempts,
            )
            return "succeeded"
        except MissingRunError as exc:
            db.rollback()
            return _record_failure(
                job_id,
                settings,
                now,
                code="run_not_found",
                message=str(exc),
                permanent=False,
            )
        except PermanentJobError as exc:
            db.rollback()
            return _record_failure(
                job_id,
                settings,
                now,
                code=exc.code,
                message=exc.message,
                permanent=True,
            )
        except Exception as exc:  # noqa: BLE001 - transient (DB error etc.)
            db.rollback()
            logger.warning(
                "job error job_id=%s run_id=%s op=%s: %s: %s",
                job_id,
                run_id,
                op,
                type(exc).__name__,
                str(exc)[:300],
            )
            return _record_failure(
                job_id,
                settings,
                now,
                code="transient_error",
                message=f"{type(exc).__name__}: {str(exc)[:300]}",
                permanent=False,
            )
    finally:
        db.close()


def run_due_jobs(
    settings: Settings | None = None,
    *,
    now: datetime | None = None,
    limit: int | None = None,
    worker_id: str = "test-worker",
) -> dict[str, int]:
    """Process currently-due jobs (used by tests and ``--once``).

    ``now`` is injected so retry/lease timing can be tested deterministically;
    jobs scheduled in the future (backoff) are not picked up until ``now``
    advances.
    """

    settings = settings or get_settings()
    now = now or utcnow()
    stats = {"succeeded": 0, "retry": 0, "dead_letter": 0, "skipped": 0, "claimed": 0}
    processed = 0
    while True:
        batch_limit = 25
        if limit is not None:
            remaining = limit - processed
            if remaining <= 0:
                break
            batch_limit = min(batch_limit, remaining)
        db = SessionLocal()
        try:
            jobs = claim_jobs(db, settings, worker_id, limit=batch_limit, now=now)
        finally:
            db.close()
        if not jobs:
            break
        stats["claimed"] += len(jobs)
        for job in jobs:
            outcome = process_job(settings, job.id, worker_id, now=now)
            stats[outcome] = stats.get(outcome, 0) + 1
            processed += 1
    return stats


# ---------------------------------------------------------------------------
# Maintenance: stale runs, retention, old jobs/batches
# ---------------------------------------------------------------------------


def run_maintenance(
    settings: Settings | None = None, *, now: datetime | None = None
) -> dict[str, int]:
    """One maintenance pass.  Safe to run concurrently with workers."""

    settings = settings or get_settings()
    now = now or utcnow()
    stats: dict[str, int] = {
        "runs_interrupted": 0,
        "traces_deleted": 0,
        "threads_deleted": 0,
        "jobs_deleted": 0,
        "batches_deleted": 0,
    }
    db = SessionLocal()
    try:
        # -- 1) stale non-terminal runs -> interrupted ----------------------
        if settings.run_timeout_seconds > 0:
            cutoff = now - timedelta(seconds=int(settings.run_timeout_seconds))
            stale = (
                db.execute(
                    select(Run)
                    .where(Run.status.in_(NON_TERMINAL), Run.start_time < cutoff)
                    .with_for_update(skip_locked=True)
                )
                .scalars()
                .all()
            )
            trace_keys: set[tuple[uuid.UUID, str]] = set()
            for run in stale:
                run.status = "interrupted"
                if run.end_time is None:
                    run.end_time = now
                if not run.error:
                    run.error = {
                        "message": f"Run timed out after {settings.run_timeout_seconds} seconds without completing",
                        "type": "timeout",
                        "code": "run_timeout",
                    }
                run.updated_at = now
                run.cost_estimate = _estimate_cost(run, now)
                trace_keys.add((run.project_id, run.trace_id))
                stats["runs_interrupted"] += 1
            if stale:
                db.flush()
                for project_id, trace_id in trace_keys:
                    recompute_trace(db, project_id, trace_id, now)
                db.commit()

        # -- 2) per-project retention ---------------------------------------
        from .models import Project  # local import to keep module import graph simple

        project_rows = db.execute(
            select(Project.id, Project.retention_days).where(
                Project.retention_days.is_not(None)
            )
        ).all()
        for project_id, retention_days in project_rows:
            if retention_days is None:
                continue
            trace_cutoff = now - timedelta(days=int(retention_days))
            deleted_ids = (
                db.execute(
                    delete(Trace)
                    .where(
                        Trace.project_id == project_id,
                        Trace.start_time < trace_cutoff,
                    )
                    .returning(Trace.id)
                )
                .scalars()
                .all()
            )
            if deleted_ids:
                stats["traces_deleted"] += len(deleted_ids)
            # Remove threads that no longer have any traces or runs.
            orphan_condition = (
                ~select(Trace.id)
                .where(
                    Trace.project_id == Thread.project_id,
                    Trace.thread_id == Thread.id,
                )
                .exists()
            ) & (
                ~select(Run.id)
                .where(
                    Run.project_id == Thread.project_id,
                    Run.thread_id == Thread.id,
                )
                .exists()
            )
            deleted_threads = (
                db.execute(
                    delete(Thread)
                    .where(Thread.project_id == project_id, orphan_condition)
                    .returning(Thread.id)
                )
                .scalars()
                .all()
            )
            stats["threads_deleted"] += len(deleted_threads)
            db.commit()

        # -- 3) old succeeded / dead-letter jobs and batches ----------------
        job_cutoff = now - timedelta(hours=float(settings.job_retention_hours))
        dead_cutoff = now - timedelta(hours=float(settings.dead_letter_retention_hours))
        finished_at = func.coalesce(
            IngestionJob.completed_at, IngestionJob.updated_at, IngestionJob.created_at
        )
        deleted_jobs = db.execute(
            delete(IngestionJob)
            .where(
                (
                    (IngestionJob.status == "succeeded")
                    & (finished_at < job_cutoff)
                )
                | (
                    (IngestionJob.status == "dead_letter")
                    & (finished_at < dead_cutoff)
                )
            )
            .returning(IngestionJob.id)
        ).scalars().all()
        stats["jobs_deleted"] += len(deleted_jobs)

        deleted_batches = db.execute(
            delete(IngestionBatch)
            .where(IngestionBatch.created_at < job_cutoff)
            .returning(IngestionBatch.id)
        ).scalars().all()
        stats["batches_deleted"] += len(deleted_batches)

        # Defensive: terminal jobs should never retain a payload.
        db.execute(
            update(IngestionJob)
            .where(
                IngestionJob.status.in_(("succeeded", "dead_letter")),
                IngestionJob.payload != text("'{}'::jsonb"),
            )
            .values(payload={})
        )
        db.commit()
        return stats
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


# ---------------------------------------------------------------------------
# Heartbeat / readiness / --check
# ---------------------------------------------------------------------------


def _write_heartbeat(
    db: Session, *, worker_id: str, started_at: datetime, settings: Settings, now: datetime
) -> None:
    stmt = (
        pg_insert(WorkerHeartbeat)
        .values(
            worker_id=worker_id,
            hostname=socket.gethostname(),
            pid=os.getpid(),
            started_at=started_at,
            last_heartbeat_at=now,
            info={
                "version": APP_VERSION,
                "concurrency": settings.worker_concurrency,
                "pid": os.getpid(),
            },
        )
        .on_conflict_do_update(
            index_elements=["worker_id"],
            set_={
                "last_heartbeat_at": now,
                "hostname": socket.gethostname(),
                "pid": os.getpid(),
                "info": {
                    "version": APP_VERSION,
                    "concurrency": settings.worker_concurrency,
                    "pid": os.getpid(),
                },
            },
        )
    )
    db.execute(stmt)
    db.commit()


def worker_heartbeat_status(
    db: Session, settings: Settings | None = None
) -> dict[str, Any]:
    """Return ``{status: ok|stale|unknown, last_seen_at: ISO|null}`` using DB time."""

    settings = settings or get_settings()
    row = db.execute(
        select(func.max(WorkerHeartbeat.last_heartbeat_at), func.now())
    ).one()
    latest, db_now = row[0], row[1]
    if latest is None:
        return {"status": "unknown", "last_seen_at": None}
    cutoff = db_now - timedelta(seconds=int(settings.worker_heartbeat_stale_seconds))
    return {
        "status": "ok" if latest >= cutoff else "stale",
        "last_seen_at": iso(latest),
    }


def check_worker_health(settings: Settings | None = None) -> int:
    """``--check``: exit 0 iff a fresh worker heartbeat exists."""

    settings = settings or get_settings()
    try:
        db = SessionLocal()
        try:
            state = worker_heartbeat_status(db, settings)
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        print(f"worker check failed: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
        return 1
    age = ""
    print(f"worker heartbeat: status={state['status']} last_seen_at={state['last_seen_at']} {age}".strip())
    return 0 if state["status"] == "ok" else 1


# ---------------------------------------------------------------------------
# Long-running worker loop
# ---------------------------------------------------------------------------


def _worker_thread(
    settings: Settings,
    worker_id: str,
    stop_event: threading.Event,
    counters: dict[str, int],
    lock: threading.Lock,
) -> None:
    claim_batch = max(1, min(8, int(settings.worker_concurrency)))
    while not stop_event.is_set():
        jobs: list[IngestionJob] = []
        try:
            db = SessionLocal()
            try:
                jobs = claim_jobs(db, settings, worker_id, limit=claim_batch, now=utcnow())
            finally:
                db.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning("claim failed: %s: %s", type(exc).__name__, str(exc)[:200])
            stop_event.wait(min(1.0, settings.worker_poll_interval))
            continue
        if not jobs:
            stop_event.wait(settings.worker_poll_interval)
            continue
        # Process the whole small claimed batch even if a stop was requested,
        # so graceful shutdown does not leave claimed jobs to wait for lease
        # recovery.
        for job in jobs:
            outcome = process_job(settings, job.id, worker_id, now=utcnow())
            with lock:
                counters[outcome] = counters.get(outcome, 0) + 1


def _heartbeat_thread(
    settings: Settings,
    worker_id: str,
    started_at: datetime,
    stop_event: threading.Event,
) -> None:
    while not stop_event.is_set():
        try:
            db = SessionLocal()
            try:
                _write_heartbeat(
                    db,
                    worker_id=worker_id,
                    started_at=started_at,
                    settings=settings,
                    now=utcnow(),
                )
            finally:
                db.close()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "heartbeat write failed: %s: %s", type(exc).__name__, str(exc)[:200]
            )
        if stop_event.wait(settings.worker_heartbeat_interval_seconds):
            break


def run_worker(settings: Settings | None = None, *, once: bool = False) -> int:
    settings = settings or get_settings()
    stop_event = threading.Event()
    started_at = utcnow()
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    if once:
        ok = wait_for_database(timeout=30, require_schema=True)
        if not ok:
            logger.error("database/schema not ready; --once aborted")
            return 1
        stats = run_due_jobs(settings, worker_id=worker_id)
        maint = run_maintenance(settings)
        logger.info("once run complete: jobs=%s maintenance=%s", stats, maint)
        return 0

    def _handle_signal(signum: int, _frame: Any) -> None:
        if stop_event.is_set():
            return
        logger.info("received signal %s; shutting down gracefully...", signum)
        stop_event.set()

    signals = [signal.SIGTERM, signal.SIGINT]
    # On Windows, CTRL_BREAK_EVENT is the graceful console signal; support it in
    # addition to SIGTERM/SIGINT (compose uses SIGTERM on Linux).
    if hasattr(signal, "SIGBREAK"):  # pragma: no cover - platform specific
        signals.append(signal.SIGBREAK)
    for sig in signals:
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):  # pragma: no cover - not main thread / unsupported
            pass

    logger.info(
        "worker starting worker_id=%s concurrency=%s poll=%.2fs lease=%ss max_attempts=%s",
        worker_id,
        settings.worker_concurrency,
        settings.worker_poll_interval,
        settings.job_lease_seconds,
        settings.job_max_attempts,
    )
    ok = wait_for_database(require_schema=True, stop_event=stop_event)
    if not ok or stop_event.is_set():
        logger.info("worker stopped before the database became ready")
        return 0

    counters: dict[str, int] = {"succeeded": 0, "retry": 0, "dead_letter": 0, "skipped": 0}
    lock = threading.Lock()

    hb = threading.Thread(
        target=_heartbeat_thread,
        args=(settings, worker_id, started_at, stop_event),
        name="opensmith-heartbeat",
        daemon=True,
    )
    hb.start()

    threads: list[threading.Thread] = []
    for i in range(int(settings.worker_concurrency)):
        t = threading.Thread(
            target=_worker_thread,
            args=(settings, worker_id, stop_event, counters, lock),
            name=f"opensmith-worker-{i}",
            daemon=True,
        )
        t.start()
        threads.append(t)

    next_scan = time.monotonic() + float(settings.retention_scan_seconds)
    # Run one maintenance pass at startup, then periodically.
    try:
        _safe_maintenance(settings)
    except Exception as exc:  # noqa: BLE001
        logger.warning("startup maintenance failed: %s", type(exc).__name__)

    try:
        while not stop_event.is_set():
            if stop_event.wait(min(1.0, max(0.05, settings.worker_poll_interval))):
                break
            if time.monotonic() >= next_scan:
                _safe_maintenance(settings)
                next_scan = time.monotonic() + float(settings.retention_scan_seconds)
    except KeyboardInterrupt:  # pragma: no cover
        stop_event.set()

    logger.info("worker stopping; waiting for in-flight jobs...")
    deadline = time.monotonic() + max(5.0, float(settings.job_lease_seconds))
    for t in threads:
        t.join(timeout=max(0.5, deadline - time.monotonic()))
    hb.join(timeout=2.0)

    # Remove our heartbeat row so /ready reflects shutdown promptly.
    try:
        db = SessionLocal()
        try:
            db.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.worker_id == worker_id))
            db.commit()
        finally:
            db.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("could not remove heartbeat row: %s", type(exc).__name__)

    with lock:
        logger.info("worker stopped; counters=%s", dict(counters))
    try:
        engine.dispose()
    except Exception:  # pragma: no cover
        pass
    return 0


def _safe_maintenance(settings: Settings) -> None:
    try:
        stats = run_maintenance(settings)
        if any(stats.values()):
            logger.info("maintenance: %s", stats)
    except Exception as exc:  # noqa: BLE001
        logger.warning("maintenance failed: %s: %s", type(exc).__name__, str(exc)[:200])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.worker", description="OpenSmith durable ingestion worker"
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="exit 0 iff a fresh worker heartbeat exists (for container healthchecks)",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="process currently-due jobs and run maintenance once, then exit",
    )
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=os.environ.get("OPENSMITH_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    # SQLAlchemy engine logs at INFO only if explicitly requested; keep quiet.
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)

    settings = get_settings()
    if args.check:
        return check_worker_health(settings)
    return run_worker(settings, once=args.once)


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
