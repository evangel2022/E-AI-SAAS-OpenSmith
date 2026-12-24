"""Dashboard analytics computed with real SQL aggregates.

Definitions follow docs/API.md §5.4 exactly (and are echoed in
``data_quality``):

* trace_count -> traces whose ``start_time`` is in range
* run_count -> runs whose ``start_time`` is in range
* terminal runs -> succeeded | failed | cancelled | interrupted
* success_rate = succeeded / terminal; error_rate = failed / terminal (fraction
  0..1, null when terminal == 0)
* latency = ``end_time - start_time`` in ms over terminal runs with both
  timestamps; avg / percentile_cont(0.5) / percentile_cont(0.95); histogram is
  cumulative with a final overflow bucket (> 30s) keyed by ``le_ms: null``
* tokens and cost are summed over runs whose ``start_time`` is in range;
  unpriced runs are excluded from cost and counted
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import bindparam, select, text
from sqlalchemy.orm import Session

from .errors import ApiError
from .models import Run
from .pricing import aggregate_cost_from_sums
from .serializers import run_dict
from .timeutil import ensure_utc, iso, parse_iso, utcnow

RANGE_PRESETS = ("24h", "7d", "30d", "all")
TERMINAL_SQL = "('succeeded','failed','cancelled','interrupted')"
LATENCY_EXPR = (
    "EXTRACT(EPOCH FROM (end_time - start_time)) * 1000.0"
)
LATENCY_WHERE = f"status IN {TERMINAL_SQL} AND end_time IS NOT NULL"
BUCKET_LIMIT = 2000

RATES_BASIS = "succeeded and failed / terminal runs in range"
LATENCY_BASIS = "terminal runs in range with start_time/end_time"
COST_BASIS = "sum of estimated_cost for priced runs; unpriced runs excluded and counted"

NOTES = [
    "Trace count: traces whose start_time is in range; run count: runs whose start_time is in range. A trace can span beyond the window.",
    "Terminal runs = succeeded, failed, cancelled, interrupted. success_rate = succeeded/terminal; error_rate = failed/terminal; both are fractions 0..1 and null when terminal_run_count is 0. Cancelled and interrupted runs are in the denominator and are not counted as errors.",
    "Latency = end_time - start_time in ms over terminal runs with both timestamps; avg, p50 = percentile_cont(0.5), p95 = percentile_cont(0.95). The histogram is cumulative (le_ms) with a final overflow bucket (le_ms null) for > 30s.",
    "Tokens and cost are summed over runs whose start_time is in range; unpriced runs are excluded from cost and counted in unpriced_run_count. Unknown models are never treated as $0.",
    "running_run_count includes pending and running runs in range.",
    "Time bounds are inclusive on start_time in UTC. range.preset is 'custom' when from/to overrides are supplied. Custom ranges use daily buckets, or weekly buckets when longer than 90 days; 24h uses hourly buckets; 7d/30d use daily buckets.",
    "Cost values are reference estimates from the bundled price table, not vendor bills.",
]


def _floor_bucket(value: datetime, bucket: str) -> datetime:
    dt = ensure_utc(value)
    if bucket == "hour":
        return dt.replace(minute=0, second=0, microsecond=0)
    if bucket == "week":
        midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        return midnight - timedelta(days=midnight.weekday())
    return dt.replace(hour=0, minute=0, second=0, microsecond=0)


def _buckets(from_dt: datetime, to_dt: datetime, bucket: str) -> list[datetime]:
    start = _floor_bucket(from_dt, bucket)
    end = _floor_bucket(to_dt, bucket)
    step = {"hour": timedelta(hours=1), "day": timedelta(days=1), "week": timedelta(days=7)}[bucket]
    out: list[datetime] = []
    cur = start
    while cur <= end:
        out.append(cur)
        cur = cur + step
        if len(out) > BUCKET_LIMIT:
            raise ApiError(
                422,
                "validation_error",
                f"Requested time range produces more than {BUCKET_LIMIT} buckets; narrow the range",
                fields={"from": "range too large"},
            )
    return out


def _bind_expanding(stmt: Any) -> Any:
    return stmt.bindparams(bindparam("pids", expanding=True))


def _pids(project_ids: list[uuid.UUID]) -> list[str]:
    return [str(p) for p in project_ids]


def resolve_range(
    db: Session,
    project_ids: list[uuid.UUID],
    *,
    range_preset: str | None,
    from_raw: str | None,
    to_raw: str | None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Resolve the requested range into concrete UTC bounds and bucket size."""

    now = now or utcnow()
    preset = (range_preset or "24h").strip().lower()
    if preset not in RANGE_PRESETS:
        raise ApiError(
            422,
            "validation_error",
            f"Invalid range '{range_preset}'; expected one of {', '.join(RANGE_PRESETS)}",
            fields={"range": f"must be one of {', '.join(RANGE_PRESETS)}"},
        )

    if from_raw is not None or to_raw is not None:
        if from_raw is None or to_raw is None:
            raise ApiError(
                422,
                "validation_error",
                "Both 'from' and 'to' must be supplied together",
                fields={
                    "from": "required when 'to' is supplied" if from_raw is None else "",
                    "to": "required when 'from' is supplied" if to_raw is None else "",
                },
            )
        try:
            from_dt = parse_iso(from_raw)
            to_dt = parse_iso(to_raw)
        except (ValueError, TypeError):
            raise ApiError(
                422,
                "validation_error",
                "'from' and 'to' must be valid ISO-8601 timestamps",
                fields={"from": "must be ISO-8601", "to": "must be ISO-8601"},
            )
        if to_dt <= from_dt:
            raise ApiError(
                422,
                "validation_error",
                "'to' must be after 'from'",
                fields={"to": "must be after 'from'"},
            )
        span = to_dt - from_dt
        bucket = "week" if span > timedelta(days=90) else "day"
        return {
            "preset": "custom",
            "from": from_dt,
            "to": to_dt,
            "bucket": bucket,
        }

    to_dt = ensure_utc(now)
    if preset == "24h":
        return {"preset": preset, "from": to_dt - timedelta(hours=24), "to": to_dt, "bucket": "hour"}
    if preset == "7d":
        return {"preset": preset, "from": to_dt - timedelta(days=7), "to": to_dt, "bucket": "day"}
    if preset == "30d":
        return {"preset": preset, "from": to_dt - timedelta(days=30), "to": to_dt, "bucket": "day"}

    # "all": start at the earliest data point in scope; fall back to 24h.
    earliest: datetime | None = None
    if project_ids:
        pids = _pids(project_ids)
        row = db.execute(
            _bind_expanding(
                text(
                    "SELECT min(start_time) FROM ("
                    " SELECT start_time FROM traces WHERE project_id::text IN :pids"
                    " UNION ALL"
                    " SELECT start_time FROM runs WHERE project_id::text IN :pids"
                    ") s"
                )
            ),
            {"pids": pids},
        ).one()
        earliest = row[0]
    if earliest is None or earliest >= to_dt:
        from_dt = to_dt - timedelta(hours=24)
        bucket = "hour"
    else:
        from_dt = ensure_utc(earliest)
        bucket = "week" if (to_dt - from_dt) > timedelta(days=90) else "day"
    return {"preset": "all", "from": from_dt, "to": to_dt, "bucket": bucket}


def compute_dashboard(
    db: Session,
    project_ids: list[uuid.UUID],
    *,
    project_id_param: uuid.UUID | None,
    range_preset: str | None = None,
    from_raw: str | None = None,
    to_raw: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or utcnow()
    rng = resolve_range(
        db,
        project_ids,
        range_preset=range_preset,
        from_raw=from_raw,
        to_raw=to_raw,
        now=now,
    )
    from_dt: datetime = rng["from"]
    to_dt: datetime = rng["to"]
    bucket: str = rng["bucket"]

    pids = _pids(project_ids)
    has_scope = bool(pids)
    params: dict[str, Any] = {
        "pids": pids,
        "from_ts": from_dt,
        "to_ts": to_dt,
    }

    def _exec(sql: str, extra: dict[str, Any] | None = None) -> list[Any]:
        if not has_scope:
            return []
        bind = dict(params)
        if extra:
            bind.update(extra)
        return db.execute(_bind_expanding(text(sql)), bind).all()

    # -- trace count ---------------------------------------------------------
    trace_count = 0
    if has_scope:
        trace_count = int(
            _exec(
                "SELECT count(*) FROM traces WHERE project_id::text IN :pids "
                "AND start_time >= :from_ts AND start_time <= :to_ts"
            )[0][0]
        )

    # -- run metrics ---------------------------------------------------------
    metrics_row = None
    if has_scope:
        rows = _exec(
            f"""
            SELECT
                count(*) AS run_count,
                count(*) FILTER (WHERE status IN {TERMINAL_SQL}) AS terminal_run_count,
                count(*) FILTER (WHERE status = 'succeeded') AS succeeded_run_count,
                count(*) FILTER (WHERE status = 'failed') AS failed_run_count,
                count(*) FILTER (WHERE status IN ('pending','running')) AS running_run_count,
                avg({LATENCY_EXPR}) FILTER (WHERE {LATENCY_WHERE}) AS avg_latency_ms,
                percentile_cont(0.5) WITHIN GROUP (ORDER BY CASE WHEN {LATENCY_WHERE} THEN {LATENCY_EXPR} END) AS p50_latency_ms,
                percentile_cont(0.95) WITHIN GROUP (ORDER BY CASE WHEN {LATENCY_WHERE} THEN {LATENCY_EXPR} END) AS p95_latency_ms,
                COALESCE(SUM((token_usage->>'input_tokens')::bigint), 0) AS input_tokens,
                COALESCE(SUM((token_usage->>'output_tokens')::bigint), 0) AS output_tokens,
                COALESCE(SUM((token_usage->>'total_tokens')::bigint), 0) AS total_tokens,
                COALESCE(SUM((token_usage->>'cached_tokens')::bigint), 0) AS cached_tokens,
                COALESCE(SUM((token_usage->>'reasoning_tokens')::bigint), 0) AS reasoning_tokens,
                COALESCE(SUM(CASE WHEN cost_estimate->>'status' = 'estimated'
                                  THEN (cost_estimate->>'estimated_cost')::numeric ELSE 0 END), 0) AS cost_sum,
                count(*) FILTER (WHERE cost_estimate->>'status' = 'estimated') AS priced_run_count,
                count(*) FILTER (WHERE cost_estimate->>'status' = 'unpriced') AS unpriced_run_count
            FROM runs
            WHERE project_id::text IN :pids
              AND start_time >= :from_ts AND start_time <= :to_ts
            """
        )
        metrics_row = rows[0]

    if metrics_row is not None:
        run_count = int(metrics_row.run_count)
        terminal_run_count = int(metrics_row.terminal_run_count)
        succeeded = int(metrics_row.succeeded_run_count)
        failed = int(metrics_row.failed_run_count)
        success_rate = round(succeeded / terminal_run_count, 6) if terminal_run_count else None
        error_rate = round(failed / terminal_run_count, 6) if terminal_run_count else None
        avg_latency = (
            round(float(metrics_row.avg_latency_ms), 3)
            if metrics_row.avg_latency_ms is not None
            else None
        )
        p50 = (
            round(float(metrics_row.p50_latency_ms), 3)
            if metrics_row.p50_latency_ms is not None
            else None
        )
        p95 = (
            round(float(metrics_row.p95_latency_ms), 3)
            if metrics_row.p95_latency_ms is not None
            else None
        )
        metrics = {
            "trace_count": trace_count,
            "run_count": run_count,
            "terminal_run_count": terminal_run_count,
            "success_rate": success_rate,
            "error_rate": error_rate,
            "running_run_count": int(metrics_row.running_run_count),
            "avg_latency_ms": avg_latency,
            "p50_latency_ms": p50,
            "p95_latency_ms": p95,
            "input_tokens": int(metrics_row.input_tokens),
            "output_tokens": int(metrics_row.output_tokens),
            "total_tokens": int(metrics_row.total_tokens),
            "cached_tokens": int(metrics_row.cached_tokens),
            "reasoning_tokens": int(metrics_row.reasoning_tokens),
            "estimated_cost_usd": round(float(metrics_row.cost_sum), 10),
            "priced_run_count": int(metrics_row.priced_run_count),
            "unpriced_run_count": int(metrics_row.unpriced_run_count),
        }
    else:
        metrics = {
            "trace_count": 0,
            "run_count": 0,
            "terminal_run_count": 0,
            "success_rate": None,
            "error_rate": None,
            "running_run_count": 0,
            "avg_latency_ms": None,
            "p50_latency_ms": None,
            "p95_latency_ms": None,
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cached_tokens": 0,
            "reasoning_tokens": 0,
            "estimated_cost_usd": 0.0,
            "priced_run_count": 0,
            "unpriced_run_count": 0,
        }

    # -- trends --------------------------------------------------------------
    bucket_starts = _buckets(from_dt, to_dt, bucket)
    run_trend_map: dict[datetime, Any] = {}
    trace_trend_map: dict[datetime, int] = {}
    if has_scope:
        run_rows = _exec(
            f"""
            SELECT date_trunc(:bucket, start_time) AS bucket_start,
                count(*) AS run_count,
                count(*) FILTER (WHERE status IN {TERMINAL_SQL}) AS terminal_run_count,
                count(*) FILTER (WHERE status = 'failed') AS failed_run_count,
                avg({LATENCY_EXPR}) FILTER (WHERE {LATENCY_WHERE}) AS avg_latency_ms,
                COALESCE(SUM((token_usage->>'total_tokens')::bigint), 0) AS total_tokens,
                COALESCE(SUM(CASE WHEN cost_estimate->>'status' = 'estimated'
                                  THEN (cost_estimate->>'estimated_cost')::numeric ELSE 0 END), 0) AS cost_sum
            FROM runs
            WHERE project_id::text IN :pids
              AND start_time >= :from_ts AND start_time <= :to_ts
            GROUP BY 1
            """,
            {"bucket": bucket},
        )
        for row in run_rows:
            run_trend_map[ensure_utc(row.bucket_start)] = row
        trace_rows = _exec(
            """
            SELECT date_trunc(:bucket, start_time) AS bucket_start, count(*) AS trace_count
            FROM traces
            WHERE project_id::text IN :pids
              AND start_time >= :from_ts AND start_time <= :to_ts
            GROUP BY 1
            """,
            {"bucket": bucket},
        )
        for row in trace_rows:
            trace_trend_map[ensure_utc(row.bucket_start)] = int(row.trace_count)

    trends: list[dict[str, Any]] = []
    for b in bucket_starts:
        row = run_trend_map.get(b)
        if row is None:
            trends.append(
                {
                    "bucket_start": iso(b),
                    "trace_count": trace_trend_map.get(b, 0),
                    "run_count": 0,
                    "terminal_run_count": 0,
                    "error_rate": None,
                    "avg_latency_ms": None,
                    "total_tokens": 0,
                    "estimated_cost_usd": 0.0,
                }
            )
        else:
            terminal = int(row.terminal_run_count)
            failed = int(row.failed_run_count)
            trends.append(
                {
                    "bucket_start": iso(b),
                    "trace_count": trace_trend_map.get(b, 0),
                    "run_count": int(row.run_count),
                    "terminal_run_count": terminal,
                    "error_rate": round(failed / terminal, 6) if terminal else None,
                    "avg_latency_ms": (
                        round(float(row.avg_latency_ms), 3)
                        if row.avg_latency_ms is not None
                        else None
                    ),
                    "total_tokens": int(row.total_tokens),
                    "estimated_cost_usd": round(float(row.cost_sum), 10),
                }
            )

    # -- model distribution --------------------------------------------------
    models: list[dict[str, Any]] = []
    if has_scope:
        for row in _exec(
            """
            SELECT model, provider,
                count(*) AS run_count,
                COALESCE(SUM((token_usage->>'total_tokens')::bigint), 0) AS total_tokens,
                COALESCE(SUM(CASE WHEN cost_estimate->>'status' = 'estimated'
                                  THEN (cost_estimate->>'estimated_cost')::numeric ELSE 0 END), 0) AS cost_sum,
                count(*) FILTER (WHERE cost_estimate->>'status' = 'unpriced') AS unpriced_run_count
            FROM runs
            WHERE project_id::text IN :pids
              AND start_time >= :from_ts AND start_time <= :to_ts
              AND model IS NOT NULL AND model <> ''
            GROUP BY model, provider
            ORDER BY run_count DESC, model ASC, provider ASC NULLS LAST
            """
        ):
            models.append(
                {
                    "model": row.model,
                    "provider": row.provider,
                    "run_count": int(row.run_count),
                    "total_tokens": int(row.total_tokens),
                    "estimated_cost_usd": round(float(row.cost_sum), 10),
                    "unpriced_run_count": int(row.unpriced_run_count),
                }
            )

    # -- run type distribution ----------------------------------------------
    run_types: list[dict[str, Any]] = []
    if has_scope:
        for row in _exec(
            """
            SELECT run_type, count(*) AS run_count
            FROM runs
            WHERE project_id::text IN :pids
              AND start_time >= :from_ts AND start_time <= :to_ts
            GROUP BY run_type
            ORDER BY run_count DESC, run_type ASC
            """
        ):
            run_types.append({"run_type": row.run_type, "run_count": int(row.run_count)})

    # -- latency histogram ----------------------------------------------------
    le_values = [50, 100, 250, 500, 1000, 2500, 5000, 10000, 30000]
    histogram: list[dict[str, Any]] = [
        {"le_ms": le, "count": 0} for le in le_values
    ] + [{"le_ms": None, "count": 0}]
    if has_scope:
        hist_select = ",\n".join(
            f"count(*) FILTER (WHERE lat <= {le}) AS le_{le}" for le in le_values
        )
        row = _exec(
            f"""
            SELECT {hist_select},
                count(*) FILTER (WHERE lat > 30000) AS overflow
            FROM (
                SELECT {LATENCY_EXPR} AS lat
                FROM runs
                WHERE project_id::text IN :pids
                  AND start_time >= :from_ts AND start_time <= :to_ts
                  AND {LATENCY_WHERE}
            ) s
            """
        )[0]
        for idx, le in enumerate(le_values):
            histogram[idx]["count"] = int(row[idx])
        histogram[-1]["count"] = int(row[len(le_values)])

    # -- recent runs ----------------------------------------------------------
    recent_runs: list[dict[str, Any]] = []
    if has_scope:
        recent = (
            db.execute(
                select(Run)
                .where(
                    Run.project_id.in_(project_ids),
                    Run.start_time >= from_dt,
                    Run.start_time <= to_dt,
                )
                .order_by(Run.start_time.desc(), Run.created_at.desc(), Run.id.desc())
                .limit(10)
            )
            .scalars()
            .all()
        )
        recent_runs = [run_dict(run, now=now) for run in recent]

    return {
        "generated_at": iso(now),
        "project_id": str(project_id_param) if project_id_param is not None else None,
        "range": {
            "preset": rng["preset"],
            "from": iso(from_dt),
            "to": iso(to_dt),
            "bucket": bucket,
        },
        "metrics": metrics,
        "trends": trends,
        "models": models,
        "run_types": run_types,
        "latency_histogram": histogram,
        "recent_runs": recent_runs,
        "data_quality": {
            "rates_basis": RATES_BASIS,
            "latency_basis": LATENCY_BASIS,
            "cost_basis": COST_BASIS,
            "notes": NOTES,
        },
    }
