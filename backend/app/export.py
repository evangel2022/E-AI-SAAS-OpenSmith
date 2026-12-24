"""NDJSON project export.

Record order is deterministic: ``export_meta``, then all ``trace`` summaries
(``start_time ASC, id ASC``), all ``run`` rows (``start_time ASC, trace_id ASC,
id ASC``), all ``thread`` summaries (``id ASC``), all ``feedback`` rows
(``created_at ASC, id ASC``).  No passwords, API-key hashes, or session tokens
exist in these records.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from .config import APP_VERSION, DATA_FORMAT_VERSION
from .models import Feedback, Project, Run, Thread
from .queries import _THREAD_RUNS_SQL, _TRACE_LATERAL, _trace_summary_from_row
from .serializers import feedback_dict, project_dict, run_dict, thread_summary_dict
from .timeutil import iso, utcnow

logger = logging.getLogger("opensmith.export")


def export_filename(slug: str, now: datetime) -> str:
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    return f"opensmith-{slug}-{stamp}.ndjson"


def _line(record: dict[str, Any]) -> str:
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"


def iter_export(db: Session, project: Project, *, now: datetime | None = None) -> Iterator[str]:
    """Yield NDJSON lines for one project (one DB snapshot inside a transaction)."""

    now = now or utcnow()
    pid = project.id

    counts = {
        "traces": int(
            db.execute(text("SELECT count(*) FROM traces WHERE project_id = :pid"), {"pid": pid}).scalar_one()
        ),
        "runs": int(
            db.execute(text("SELECT count(*) FROM runs WHERE project_id = :pid"), {"pid": pid}).scalar_one()
        ),
        "threads": int(
            db.execute(text("SELECT count(*) FROM threads WHERE project_id = :pid"), {"pid": pid}).scalar_one()
        ),
        "feedback": int(
            db.execute(text("SELECT count(*) FROM feedback WHERE project_id = :pid"), {"pid": pid}).scalar_one()
        ),
    }

    yield _line(
        {
            "type": "export_meta",
            "format": "opensmith-ndjson",
            "version": APP_VERSION,
            "data_format_version": DATA_FORMAT_VERSION,
            "exported_at": iso(now),
            "project": project_dict(project),
            "counts": counts,
        }
    )

    # -- traces --------------------------------------------------------------
    trace_rows = db.execute(
        text(
            f"SELECT t.*, agg.* FROM traces t {_TRACE_LATERAL} "
            "WHERE t.project_id = :pid ORDER BY t.start_time ASC, t.id ASC"
        ),
        {"pid": pid},
    ).all()
    for row in trace_rows:
        yield _line({"type": "trace", "data": _trace_summary_from_row(row, now)})

    # -- runs ----------------------------------------------------------------
    runs = (
        db.execute(
            select(Run)
            .where(Run.project_id == pid)
            .order_by(Run.start_time.asc(), Run.trace_id.asc(), Run.id.asc())
            .execution_options(yield_per=500)
        )
        .scalars()
        .all()
    )
    for run in runs:
        yield _line({"type": "run", "data": run_dict(run, now=now)})

    # -- threads -------------------------------------------------------------
    thread_rows = db.execute(
        text(
            """
            SELECT th.*,
                (SELECT count(*) FROM traces tr WHERE tr.project_id = th.project_id AND tr.thread_id = th.id) AS trace_count,
                (SELECT count(*) FROM runs rr WHERE """ + _THREAD_RUNS_SQL + """) AS run_count
            FROM threads th
            WHERE th.project_id = :pid
            ORDER BY th.id ASC
            """
        ),
        {"pid": pid},
    ).all()
    for row in thread_rows:
        m = row._mapping
        yield _line(
            {
                "type": "thread",
                "data": thread_summary_dict(
                    thread_id=m["id"],
                    project_id=m["project_id"],
                    title=m["title"],
                    metadata=m["metadata"],
                    trace_count=int(m["trace_count"] or 0),
                    run_count=int(m["run_count"] or 0),
                    last_activity_at=m["last_activity_at"],
                    created_at=m["created_at"],
                    updated_at=m["updated_at"],
                ),
            }
        )

    # -- feedback ------------------------------------------------------------
    feedback_rows = (
        db.execute(
            select(Feedback)
            .where(Feedback.project_id == pid)
            .order_by(Feedback.created_at.asc(), Feedback.id.asc())
            .execution_options(yield_per=500)
        )
        .scalars()
        .all()
    )
    for fb in feedback_rows:
        yield _line({"type": "feedback", "data": feedback_dict(fb)})
