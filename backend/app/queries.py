"""Read-side queries: trace explorer, trace/run/thread detail, feedback lists.

All aggregates are computed in SQL (lateral joins / correlated subqueries) to
avoid N+1 queries on the list endpoints.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam, func, select, text
from sqlalchemy.orm import Session

from .models import Feedback, Run, Thread, Trace
from .pricing import aggregate_cost_from_sums
from .serializers import (
    feedback_dict,
    run_dict,
    thread_summary_dict,
)
from .timeutil import ensure_utc, iso, live_or_duration_ms, utcnow

TERMINAL = ("succeeded", "failed", "cancelled", "interrupted")
TRACE_STATUS_VALUES = ("running", "succeeded", "failed", "cancelled", "interrupted")
RUN_TYPE_VALUES = (
    "llm",
    "tool",
    "agent",
    "chain",
    "retriever",
    "embedding",
    "reranker",
    "custom",
)


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# -- trace aggregate lateral -------------------------------------------------

_TRACE_LATERAL = """
LEFT JOIN LATERAL (
    SELECT
        count(*) AS run_count,
        COALESCE(array_agg(DISTINCT r.model) FILTER (WHERE r.model IS NOT NULL), '{}') AS models,
        COALESCE(array_agg(DISTINCT r.run_type), '{}') AS run_types,
        COALESCE(SUM((r.token_usage->>'input_tokens')::bigint), 0) AS input_tokens,
        COALESCE(SUM((r.token_usage->>'output_tokens')::bigint), 0) AS output_tokens,
        COALESCE(SUM((r.token_usage->>'total_tokens')::bigint), 0) AS total_tokens,
        COALESCE(SUM((r.token_usage->>'cached_tokens')::bigint), 0) AS cached_tokens,
        COALESCE(SUM((r.token_usage->>'reasoning_tokens')::bigint), 0) AS reasoning_tokens,
        COALESCE(SUM(CASE WHEN r.cost_estimate->>'status' = 'estimated'
                          THEN (r.cost_estimate->>'estimated_cost')::numeric ELSE 0 END), 0) AS cost_sum,
        count(*) FILTER (WHERE r.cost_estimate->>'status' = 'estimated') AS priced_run_count,
        count(*) FILTER (WHERE r.cost_estimate->>'status' = 'unpriced') AS unpriced_run_count,
        count(*) FILTER (WHERE r.cost_estimate->>'status' = 'not_applicable') AS na_run_count,
        COALESCE(SUM(CASE WHEN r.cost_estimate->>'status' = 'estimated'
                          THEN (r.cost_estimate->'billable'->>'uncached_input_tokens')::bigint ELSE 0 END), 0) AS uncached_input_tokens,
        COALESCE(SUM(CASE WHEN r.cost_estimate->>'status' = 'estimated'
                          THEN (r.cost_estimate->'billable'->>'cached_input_tokens')::bigint ELSE 0 END), 0) AS cached_input_tokens,
        COALESCE(SUM(CASE WHEN r.cost_estimate->>'status' = 'estimated'
                          THEN (r.cost_estimate->'billable'->>'output_tokens')::bigint ELSE 0 END), 0) AS billable_output_tokens
    FROM runs r
    WHERE r.project_id = t.project_id AND r.trace_id = t.id
) agg ON true
"""


def _trace_summary_from_row(row: Any, now: datetime) -> dict[str, Any]:
    m = row._mapping if hasattr(row, "_mapping") else row
    status = m["status"]
    terminal = status in TERMINAL
    duration = live_or_duration_ms(
        m["start_time"], m["end_time"], terminal=terminal, now=now
    )
    cost = aggregate_cost_from_sums(
        priced_run_count=int(m["priced_run_count"] or 0),
        unpriced_run_count=int(m["unpriced_run_count"] or 0),
        estimated_cost_sum=m["cost_sum"],
        uncached_input_tokens=int(m["uncached_input_tokens"] or 0),
        cached_input_tokens=int(m["cached_input_tokens"] or 0),
        output_tokens=int(m["billable_output_tokens"] or 0),
        not_applicable_run_count=int(m["na_run_count"] or 0),
        now=now,
    )
    return {
        "trace_id": m["id"],
        "id": m["id"],
        "project_id": str(m["project_id"]),
        "name": m["name"],
        "status": status,
        "root_run_id": m["root_run_id"],
        "thread_id": m["thread_id"],
        "start_time": iso(m["start_time"]),
        "end_time": iso(m["end_time"]),
        "duration_ms": duration,
        "tags": list(m["tags"] or []),
        "metadata": dict(m["metadata"] or {}),
        "run_count": int(m["run_count"] or 0),
        "models": sorted(str(x) for x in (m["models"] or [])),
        "run_types": sorted(str(x) for x in (m["run_types"] or [])),
        "token_usage": {
            "input_tokens": int(m["input_tokens"] or 0),
            "output_tokens": int(m["output_tokens"] or 0),
            "total_tokens": int(m["total_tokens"] or 0),
            "cached_tokens": int(m["cached_tokens"] or 0),
            "reasoning_tokens": int(m["reasoning_tokens"] or 0),
        },
        "cost_estimate": cost,
        "created_at": iso(m["created_at"]),
        "updated_at": iso(m["updated_at"]),
    }


def _trace_filters(
    project_ids: list[uuid.UUID],
    *,
    search: str | None = None,
    status: str | None = None,
    model: str | None = None,
    run_type: str | None = None,
    thread_id: str | None = None,
    from_dt: datetime | None = None,
    to_dt: datetime | None = None,
    trace_id: str | None = None,
) -> tuple[str, dict[str, Any]]:
    clauses: list[str] = ["t.project_id::text IN :pids"]
    params: dict[str, Any] = {"pids": [str(p) for p in project_ids]}
    if trace_id is not None:
        clauses.append("t.id = :tid")
        params["tid"] = trace_id
    if search:
        pattern = f"%{escape_like(search)}%"
        clauses.append(
            "(t.id ILIKE :q ESCAPE '\\' OR t.name ILIKE :q ESCAPE '\\' "
            "OR COALESCE(t.thread_id, '') ILIKE :q ESCAPE '\\' "
            "OR t.tags::text ILIKE :q ESCAPE '\\' "
            "OR EXISTS (SELECT 1 FROM runs s WHERE s.project_id = t.project_id "
            "AND s.trace_id = t.id AND s.name ILIKE :q ESCAPE '\\'))"
        )
        params["q"] = pattern
    if status:
        clauses.append("t.status = :status")
        params["status"] = status
    if model:
        clauses.append(
            "EXISTS (SELECT 1 FROM runs mr WHERE mr.project_id = t.project_id "
            "AND mr.trace_id = t.id AND lower(mr.model) = lower(:model))"
        )
        params["model"] = model
    if run_type:
        clauses.append(
            "EXISTS (SELECT 1 FROM runs rt WHERE rt.project_id = t.project_id "
            "AND rt.trace_id = t.id AND rt.run_type = :run_type)"
        )
        params["run_type"] = run_type
    if thread_id:
        clauses.append("t.thread_id = :thread_id")
        params["thread_id"] = thread_id
    if from_dt is not None:
        clauses.append("t.start_time >= :from_ts")
        params["from_ts"] = ensure_utc(from_dt)
    if to_dt is not None:
        clauses.append("t.start_time <= :to_ts")
        params["to_ts"] = ensure_utc(to_dt)
    return " AND ".join(clauses), params


def _bind_expanding(stmt: Any) -> Any:
    return stmt.bindparams(bindparam("pids", expanding=True))


def _fetch_trace_summaries(
    db: Session,
    where_sql: str,
    params: dict[str, Any],
    *,
    order_sql: str = "ORDER BY t.start_time DESC, t.id DESC",
    limit: int | None = None,
    offset: int | None = None,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    now = now or utcnow()
    sql = f"SELECT t.*, agg.* FROM traces t {_TRACE_LATERAL} WHERE {where_sql} {order_sql}"
    bind: dict[str, Any] = dict(params)
    if limit is not None:
        sql += " LIMIT :limit"
        bind["limit"] = limit
    if offset is not None:
        sql += " OFFSET :offset"
        bind["offset"] = offset
    stmt = _bind_expanding(text(sql)).bindparams(**{k: v for k, v in bind.items() if k != "pids"})
    rows = db.execute(stmt, bind).all()
    return [_trace_summary_from_row(row, now) for row in rows]


def list_traces(
    db: Session,
    project_ids: list[uuid.UUID],
    *,
    search: str | None = None,
    status: str | None = None,
    model: str | None = None,
    run_type: str | None = None,
    thread_id: str | None = None,
    from_dt: datetime | None = None,
    to_dt: datetime | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    if not project_ids:
        return {"items": [], "total": 0, "page": page, "page_size": page_size, "pages": 0}
    where_sql, params = _trace_filters(
        project_ids,
        search=search,
        status=status,
        model=model,
        run_type=run_type,
        thread_id=thread_id,
        from_dt=from_dt,
        to_dt=to_dt,
    )
    total = int(
        db.execute(
            _bind_expanding(text(f"SELECT count(*) FROM traces t WHERE {where_sql}")),
            params,
        ).scalar_one()
    )
    items = _fetch_trace_summaries(
        db,
        where_sql,
        params,
        limit=page_size,
        offset=(page - 1) * page_size,
    )
    pages = (total + page_size - 1) // page_size if total else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
    }


# -- threads -----------------------------------------------------------------


def thread_run_condition(project_id: uuid.UUID, thread_id: str):
    """ORM condition for "runs belonging to a thread".

    A run belongs to thread T when it reported ``thread_id = T`` itself, or
    when it reported no thread at all but its trace belongs to T (e.g. OTLP
    child spans when only the root span carries ``session.id``).
    """

    trace_ids = select(Trace.id).where(
        Trace.project_id == project_id, Trace.thread_id == thread_id
    )
    return (Run.project_id == project_id) & (
        (Run.thread_id == thread_id)
        | (Run.thread_id.is_(None) & Run.trace_id.in_(trace_ids))
    )


_THREAD_RUNS_SQL = (
    "rr.project_id = th.project_id AND (rr.thread_id = th.id OR "
    "(rr.thread_id IS NULL AND EXISTS (SELECT 1 FROM traces tr2 "
    "WHERE tr2.project_id = rr.project_id AND tr2.id = rr.trace_id AND tr2.thread_id = th.id)))"
)


def _thread_summary_counts(
    db: Session, project_id: uuid.UUID, thread_id: str
) -> tuple[int, int]:
    trace_count = int(
        db.execute(
            select(func.count())
            .select_from(Trace)
            .where(Trace.project_id == project_id, Trace.thread_id == thread_id)
        ).scalar_one()
    )
    run_count = int(
        db.execute(
            select(func.count())
            .select_from(Run)
            .where(thread_run_condition(project_id, thread_id))
        ).scalar_one()
    )
    return trace_count, run_count


def get_thread_summary(
    db: Session, project_id: uuid.UUID, thread_id: str | None
) -> dict[str, Any] | None:
    if not thread_id:
        return None
    thread = db.get(Thread, {"project_id": project_id, "id": thread_id})
    if thread is None:
        return None
    trace_count, run_count = _thread_summary_counts(db, project_id, thread_id)
    return thread_summary_dict(
        thread_id=thread.id,
        project_id=thread.project_id,
        title=thread.title,
        metadata=thread.metadata_,
        trace_count=trace_count,
        run_count=run_count,
        last_activity_at=thread.last_activity_at,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
    )


def list_threads(
    db: Session,
    project_ids: list[uuid.UUID],
    *,
    search: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict[str, Any]:
    if not project_ids:
        return {
            "items": [],
            "total": 0,
            "page": page,
            "page_size": page_size,
            "pages": 0,
            "thread_count": 0,
        }
    clauses = ["th.project_id::text IN :pids"]
    params: dict[str, Any] = {"pids": [str(p) for p in project_ids]}
    if search:
        pattern = f"%{escape_like(search)}%"
        clauses.append(
            "(th.id ILIKE :q ESCAPE '\\' OR COALESCE(th.title, '') ILIKE :q ESCAPE '\\' "
            "OR EXISTS (SELECT 1 FROM traces tr WHERE tr.project_id = th.project_id "
            "AND tr.thread_id = th.id AND tr.name ILIKE :q ESCAPE '\\') "
            "OR EXISTS (SELECT 1 FROM runs rr WHERE rr.project_id = th.project_id "
            "AND rr.thread_id = th.id AND rr.name ILIKE :q ESCAPE '\\'))"
        )
        params["q"] = pattern
    where_sql = " AND ".join(clauses)
    total = int(
        db.execute(
            _bind_expanding(text(f"SELECT count(*) FROM threads th WHERE {where_sql}")),
            params,
        ).scalar_one()
    )
    sql = f"""
        SELECT th.*,
            (SELECT count(*) FROM traces tr WHERE tr.project_id = th.project_id AND tr.thread_id = th.id) AS trace_count,
            (SELECT count(*) FROM runs rr WHERE {_THREAD_RUNS_SQL}) AS run_count
        FROM threads th
        WHERE {where_sql}
        ORDER BY th.last_activity_at DESC NULLS LAST, th.id ASC
        LIMIT :limit OFFSET :offset
    """
    bind = dict(params)
    bind["limit"] = page_size
    bind["offset"] = (page - 1) * page_size
    stmt = _bind_expanding(text(sql)).bindparams(
        **{k: v for k, v in bind.items() if k != "pids"}
    )
    rows = db.execute(stmt, bind).all()
    items = []
    for row in rows:
        m = row._mapping
        items.append(
            thread_summary_dict(
                thread_id=m["id"],
                project_id=m["project_id"],
                title=m["title"],
                metadata=m["metadata"],
                trace_count=int(m["trace_count"] or 0),
                run_count=int(m["run_count"] or 0),
                last_activity_at=m["last_activity_at"],
                created_at=m["created_at"],
                updated_at=m["updated_at"],
                thread_count=total,
            )
        )
    pages = (total + page_size - 1) // page_size if total else 0
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "thread_count": total,
    }


# -- feedback / run helpers --------------------------------------------------


def feedback_for_trace(
    db: Session, project_id: uuid.UUID, trace_id: str
) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            select(Feedback)
            .where(Feedback.project_id == project_id, Feedback.trace_id == trace_id)
            .order_by(Feedback.created_at.asc(), Feedback.id.asc())
        )
        .scalars()
        .all()
    )
    return [feedback_dict(fb) for fb in rows]


def feedback_for_run(
    db: Session, project_id: uuid.UUID, run_id: str
) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            select(Feedback)
            .where(Feedback.project_id == project_id, Feedback.run_id == run_id)
            .order_by(Feedback.created_at.asc(), Feedback.id.asc())
        )
        .scalars()
        .all()
    )
    return [feedback_dict(fb) for fb in rows]


def feedback_for_thread(
    db: Session, project_id: uuid.UUID, thread_id: str
) -> list[dict[str, Any]]:
    rows = (
        db.execute(
            select(Feedback)
            .join(
                Run,
                (Run.project_id == Feedback.project_id) & (Run.id == Feedback.run_id),
            )
            .where(
                Feedback.project_id == project_id,
                thread_run_condition(project_id, thread_id),
            )
            .order_by(Feedback.created_at.asc(), Feedback.id.asc())
        )
        .scalars()
        .all()
    )
    return [feedback_dict(fb) for fb in rows]


def list_feedback(
    db: Session,
    project_ids: list[uuid.UUID],
    *,
    run_id: str | None = None,
    project_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    if not project_ids:
        return {"items": []}
    stmt = select(Feedback).where(Feedback.project_id.in_(project_ids))
    if project_id is not None:
        stmt = stmt.where(Feedback.project_id == project_id)
    if run_id:
        stmt = stmt.where(Feedback.run_id == run_id)
    stmt = stmt.order_by(Feedback.created_at.asc(), Feedback.id.asc())
    rows = db.execute(stmt).scalars().all()
    return {"items": [feedback_dict(fb) for fb in rows]}


# -- detail queries ----------------------------------------------------------


def find_trace(
    db: Session,
    accessible_ids: list[uuid.UUID],
    trace_id: str,
    *,
    project_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    if not accessible_ids:
        return None
    if project_id is not None:
        ids = [project_id]
    else:
        ids = accessible_ids
    where_sql, params = _trace_filters(ids, trace_id=trace_id)
    items = _fetch_trace_summaries(
        db, where_sql, params, order_sql="ORDER BY t.start_time DESC, t.id DESC", limit=1
    )
    return items[0] if items else None


def get_trace_detail(
    db: Session,
    accessible_ids: list[uuid.UUID],
    trace_id: str,
    *,
    project_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    summary = find_trace(db, accessible_ids, trace_id, project_id=project_id)
    if summary is None:
        return None
    pid = uuid.UUID(summary["project_id"])
    runs = (
        db.execute(
            select(Run)
            .where(Run.project_id == pid, Run.trace_id == trace_id)
            .order_by(Run.start_time.asc(), Run.created_at.asc(), Run.id.asc())
        )
        .scalars()
        .all()
    )
    now = utcnow()
    feedback = feedback_for_trace(db, pid, trace_id)
    thread = get_thread_summary(db, pid, summary["thread_id"])
    return {
        "trace": summary,
        "runs": [run_dict(run, now=now) for run in runs],
        "feedback": feedback,
        "thread": thread,
    }


def find_run(
    db: Session,
    accessible_ids: list[uuid.UUID],
    run_id: str,
    *,
    project_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    if not accessible_ids:
        return None
    stmt = select(Run).where(Run.id == run_id)
    if project_id is not None:
        stmt = stmt.where(Run.project_id == project_id)
    else:
        stmt = stmt.where(Run.project_id.in_(accessible_ids))
    stmt = stmt.order_by(Run.created_at.asc(), Run.id.asc()).limit(1)
    run = db.execute(stmt).scalars().first()
    if run is None:
        return None
    now = utcnow()
    feedback = feedback_for_run(db, run.project_id, run.id)
    return {"run": run_dict(run, now=now), "feedback": feedback}


def get_thread_detail(
    db: Session,
    accessible_ids: list[uuid.UUID],
    thread_id: str,
    *,
    project_id: uuid.UUID | None = None,
) -> dict[str, Any] | None:
    if not accessible_ids:
        return None
    ids = [project_id] if project_id is not None else accessible_ids
    thread = db.execute(
        select(Thread).where(Thread.id == thread_id, Thread.project_id.in_(ids)).limit(1)
    ).scalars().first()
    if thread is None:
        return None
    pid = thread.project_id
    now = utcnow()
    traces_stmt = f"SELECT t.*, agg.* FROM traces t {_TRACE_LATERAL} WHERE t.project_id = :pid AND t.thread_id = :tid ORDER BY t.start_time ASC, t.id ASC"
    rows = db.execute(text(traces_stmt), {"pid": pid, "tid": thread_id}).all()
    traces = [_trace_summary_from_row(row, now) for row in rows]
    runs = (
        db.execute(
            select(Run)
            .where(thread_run_condition(pid, thread_id))
            .order_by(Run.start_time.asc(), Run.created_at.asc(), Run.id.asc())
        )
        .scalars()
        .all()
    )
    feedback = feedback_for_thread(db, pid, thread_id)
    trace_count, run_count = _thread_summary_counts(db, pid, thread_id)
    summary = thread_summary_dict(
        thread_id=thread.id,
        project_id=pid,
        title=thread.title,
        metadata=thread.metadata_,
        trace_count=trace_count,
        run_count=run_count,
        last_activity_at=thread.last_activity_at,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
    )
    return {
        "thread": summary,
        "traces": traces,
        "runs": [run_dict(run, now=now) for run in runs],
        "feedback": feedback,
    }
