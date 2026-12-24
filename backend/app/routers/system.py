"""Public system endpoints: /health, /ready, /meta."""

from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text

from ..config import APP_VERSION, BACKEND_DIR, DATA_FORMAT_VERSION, get_settings
from ..db import SessionLocal
from ..models import User
from ..timeutil import iso, utcnow
from ..worker import worker_heartbeat_status

logger = logging.getLogger("opensmith.system")

router = APIRouter(tags=["system"])


@router.get("/health")
def health() -> dict:
    """Liveness: does not touch the database."""

    return {"status": "ok", "version": APP_VERSION, "time": iso(utcnow())}


def _migration_state(db) -> tuple[bool, str | None, str | None]:
    """Compare alembic_version against the migration head on disk."""

    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(BACKEND_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
    except Exception as exc:  # pragma: no cover - packaging problem
        logger.error("cannot determine alembic head: %s", type(exc).__name__)
        return False, None, None
    try:
        current = db.execute(text("SELECT version_num FROM alembic_version")).scalars().first()
    except Exception:
        db.rollback()
        return False, None, head
    return bool(head is not None and current == head), current, head


@router.get("/ready")
def ready():
    """Readiness: database, migration head, and worker heartbeat."""

    settings = get_settings()
    now = utcnow()
    database = "error"
    migrations = "error"
    worker = {"status": "unknown", "last_seen_at": None}
    detail: str | None = None

    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
            database = "ok"
            ok, current, head = _migration_state(db)
            if ok:
                migrations = "ok"
            else:
                migrations = "error"
                detail = (
                    f"Database migrations are not at head (current={current or 'none'}, head={head or 'unknown'})"
                )
            try:
                worker = worker_heartbeat_status(db, settings)
            except Exception:
                db.rollback()
                worker = {"status": "unknown", "last_seen_at": None}
    except Exception as exc:  # noqa: BLE001
        logger.warning("readiness check failed: %s", type(exc).__name__)
        database = "error"
        migrations = "error"
        worker = {"status": "unknown", "last_seen_at": None}
        detail = "The database is unavailable"

    ready_ok = database == "ok" and migrations == "ok"
    worker_ok = worker.get("status") == "ok"
    status = "ok" if (ready_ok and worker_ok) else "degraded"
    body: dict = {
        "status": status,
        "version": APP_VERSION,
        "checks": {
            "database": database,
            "migrations": migrations,
            "worker": worker,
        },
        "time": iso(now),
    }
    if not ready_ok:
        body["error"] = {
            "code": "not_ready",
            "message": detail or "The service is not ready",
        }
        return JSONResponse(status_code=503, content=body)
    return body


@router.get("/meta")
def meta():
    """Version, bootstrap state and supported OTLP transport/limits."""

    settings = get_settings()
    try:
        with SessionLocal() as db:
            user_count = int(db.execute(select(func.count()).select_from(User)).scalar_one())
    except Exception as exc:  # noqa: BLE001
        logger.warning("meta failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={
                "error": {
                    "code": "not_ready",
                    "message": "The database is unavailable; cannot determine bootstrap state",
                }
            },
        )
    return {
        "version": APP_VERSION,
        "data_format_version": DATA_FORMAT_VERSION,
        "bootstrap_required": user_count == 0,
        "otlp": {
            "transport": "http",
            "protocols": ["http/protobuf", "http/json"],
            "endpoint": "/api/v1/otlp/v1/traces",
            "endpoint_base": "/api/v1/otlp",
        },
        "limits": {
            "max_payload_bytes": settings.max_payload_bytes,
            "max_batch_bytes": settings.max_batch_bytes,
            "max_batch_events": settings.max_batch_events,
            "max_string_chars": settings.max_string_chars,
            "otlp_max_body_bytes": settings.otlp_max_body_bytes,
        },
    }
