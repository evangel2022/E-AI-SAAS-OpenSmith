"""Schema/migration tests: Alembic head, constraints, indexes, downgrade/upgrade round-trip."""

from __future__ import annotations

import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

from app.config import BACKEND_DIR, get_settings
from app.db import SessionLocal
from app.models import Run, Trace
from app.timeutil import utcnow
from conftest import TEST_DATABASE_URL, new_run_ids


def _cfg() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


EXPECTED_TABLES = {
    "audit_events",
    "organizations",
    "rate_limit_buckets",
    "workspaces",
    "users",
    "memberships",
    "user_sessions",
    "projects",
    "api_keys",
    "threads",
    "traces",
    "runs",
    "feedback",
    "ingestion_jobs",
    "ingestion_batches",
    "worker_heartbeats",
}


def test_alembic_at_head_and_all_tables_exist(db):
    current = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert current == "0002_security_hardening"
    inspector = inspect(db.get_bind())
    tables = set(inspector.get_table_names())
    assert EXPECTED_TABLES <= tables
    assert "alembic_version" in tables


def test_jsonb_columns(db):
    rows = db.execute(
        text(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public' AND data_type = 'jsonb'"
        )
    ).all()
    got = {(r.table_name, r.column_name) for r in rows}
    expected = {
        ("api_keys", "scopes"),
        ("threads", "metadata"),
        ("traces", "tags"),
        ("traces", "metadata"),
        ("runs", "inputs"),
        ("runs", "outputs"),
        ("runs", "error"),
        ("runs", "metadata"),
        ("runs", "tags"),
        ("runs", "events"),
        ("runs", "token_usage"),
        ("runs", "cost_estimate"),
        ("feedback", "metadata"),
        ("ingestion_jobs", "payload"),
        ("ingestion_batches", "response"),
        ("worker_heartbeats", "info"),
        ("audit_events", "metadata"),
    }
    assert expected <= got


def test_required_indexes_exist(db):
    rows = db.execute(
        text("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
    ).scalars().all()
    names = set(rows)
    for index in (
        "ix_traces_project_start_desc",
        "ix_traces_project_status",
        "ix_traces_project_thread",
        "ix_runs_project_start_desc",
        "ix_runs_project_trace",
        "ix_runs_project_parent",
        "ix_runs_project_thread",
        "ix_runs_project_status",
        "ix_runs_project_run_type",
        "ix_runs_project_name",
        "ix_runs_project_model",
        "ix_runs_active_start",
        "ix_ingestion_jobs_status_available",
        "ix_ingestion_jobs_status_locked",
        "ix_ingestion_jobs_project_run",
        "ix_ingestion_jobs_project_run_seq",
        "uq_ingestion_jobs_project_event",
        "uq_ingestion_jobs_seq",
        "uq_feedback_project_idempotency",
        "ix_worker_heartbeats_last",
        "uq_user_sessions_token_hash",
        # 0002 security hardening
        "ix_rate_limit_buckets_window_start",
        "ix_rate_limit_buckets_updated_at",
        "ix_audit_events_org_created",
        "ix_audit_events_org_action_created",
        "ix_audit_events_actor_user",
    ):
        assert index in names, f"missing index {index}"


def test_foreign_keys_enforced_and_parent_is_logical(db):
    rows = db.execute(
        text(
            """
            SELECT conname, pg_get_constraintdef(oid) AS definition
            FROM pg_constraint WHERE contype = 'f'
            """
        )
    ).all()
    fks = {r.conname: r.definition for r in rows}
    # Composite project-isolation FKs exist.
    assert "fk_runs_trace" in fks
    assert "fk_feedback_run" in fks
    assert "fk_feedback_trace" in fks
    assert "fk_runs_thread" in fks
    assert "fk_traces_thread" in fks
    assert "fk_projects_workspace_org" in fks
    assert "fk_api_keys_rotated_from" in fks
    assert "ingestion_jobs_project_id_fkey" in fks
    assert "projects" in fks["ingestion_jobs_project_id_fkey"]
    # Parent run reference is deliberately logical: NO self-FK on runs.
    assert not any(
        "runs" in d and "parent_run_id" in d for d in fks.values()
    ), fks
    # All composite FKs reference (project_id, ...) not just id.
    assert "(project_id, trace_id)" in fks["fk_runs_trace"]
    assert "(project_id, run_id)" in fks["fk_feedback_run"]
    assert "(project_id, thread_id)" in fks["fk_runs_thread"]


def test_check_constraints_reject_bad_values(admin, project, api_key, db, other_org):
    pid = uuid.UUID(project["id"])
    trace_id = "a" * 32
    other_pid = uuid.UUID(other_org["project_id"])
    other_trace = "b" * 32
    with SessionLocal() as s:
        s.add(
            Trace(
                project_id=other_pid,
                id=other_trace,
                start_time=utcnow(),
                name="other.trace",
                status="running",
                tags=[],
                metadata_={},
                root_run_id=None,
                thread_id=None,
            )
        )
        s.commit()
    # A valid trace to hang runs off (inserted in its own transaction first).
    with SessionLocal() as s:
        s.add(
            Trace(
                project_id=pid,
                id=trace_id,
                start_time=utcnow(),
                name="constraint.trace",
                status="running",
                tags=[],
                metadata_={},
                root_run_id=None,
                thread_id=None,
            )
        )
        s.commit()

    def base_run(**overrides):
        vals = dict(
            project_id=pid,
            id="run-constraint-01",
            trace_id=trace_id,
            parent_run_id=None,
            thread_id=None,
            name="x",
            run_type="agent",
            status="running",
            start_time=utcnow(),
            inputs={},
            outputs={},
            metadata_={},
            tags=[],
            events=[],
            token_usage={"input_tokens": 0, "output_tokens": 0, "total_tokens": 0, "cached_tokens": 0, "reasoning_tokens": 0},
            cost_estimate={},
            source="sdk",
        )
        vals.update(overrides)
        return Run(**vals)

    # Invalid run_type / status / source are rejected by CHECK constraints.
    for bad in ({"run_type": "bogus"}, {"status": "bogus"}, {"source": "bogus"}):
        with SessionLocal() as s:
            s.add(base_run(**bad))
            with pytest.raises(IntegrityError):
                s.commit()
            s.rollback()

    # Logical parent reference: a nonexistent parent_run_id is allowed.
    with SessionLocal() as s:
        s.add(base_run(id="run-orphan-0001", parent_run_id="run-not-yet-exists"))
        s.commit()
    with SessionLocal() as s:
        row = s.query(Run).filter(Run.id == "run-orphan-0001").one()
        assert row.parent_run_id == "run-not-yet-exists"
        s.delete(row)
        s.commit()

    # Cross-project trace reference is rejected by the composite FK: the trace
    # exists in another project, but a run in project A cannot reference it.
    with SessionLocal() as s:
        s.add(base_run(id="run-cross-000001", trace_id=other_trace))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()
    with SessionLocal() as s:
        assert s.execute(text("SELECT count(*) FROM runs WHERE id = 'run-cross-000001'")).scalar_one() == 0

    # Feedback referencing a nonexistent run is rejected by the composite FK.
    from app.models import Feedback

    with SessionLocal() as s:
        s.add(
            Feedback(
                id=uuid.uuid4(),
                project_id=pid,
                run_id="run-does-not-exist",
                trace_id=trace_id,
                key="quality",
                score=1,
                source="user",
                metadata_={},
                created_at=utcnow(),
            )
        )
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()

    # Runs cannot reference a thread that does not exist (composite FK).
    with SessionLocal() as s:
        s.add(base_run(id="run-badthread-01", thread_id="no-such-thread"))
        with pytest.raises(IntegrityError):
            s.commit()
        s.rollback()


def test_upgrade_from_0001_preserves_v010_data(db):
    """An existing v0.1.0 (0001_initial) database upgrades in place to 0002.

    No 0001 table/row is touched: seed legacy rows while at 0001, run
    ``upgrade head``, and verify both the data and the new schema survive.
    """

    from app.db import engine
    from app.models import Organization, Workspace

    cfg = _cfg()
    engine.dispose()
    command.downgrade(cfg, "0001_initial")

    check_engine = create_engine(TEST_DATABASE_URL)
    with check_engine.connect() as c:
        tables = set(inspect(c).get_table_names())
        assert "rate_limit_buckets" not in tables
        assert "audit_events" not in tables
        assert "runs" in tables
        current = c.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert current == "0001_initial"
    check_engine.dispose()

    now = utcnow()
    org_id = uuid.uuid4()
    with SessionLocal() as s:
        s.add(Organization(id=org_id, name="Legacy Org", slug="legacy-org-0001", created_at=now, updated_at=now))
        s.flush()
        s.add(Workspace(id=uuid.uuid4(), organization_id=org_id, name="Default", slug="default", created_at=now))
        s.commit()

    command.upgrade(cfg, "head")

    check_engine = create_engine(TEST_DATABASE_URL)
    with check_engine.connect() as c:
        tables = set(inspect(c).get_table_names())
        assert EXPECTED_TABLES <= tables
        current = c.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert current == "0002_security_hardening"
        legacy = c.execute(
            text("SELECT name FROM organizations WHERE id = :id"), {"id": org_id}
        ).scalar_one()
        assert legacy == "Legacy Org"
        # New tables are usable immediately after the in-place upgrade.
        c.execute(
            text(
                "INSERT INTO rate_limit_buckets (bucket_key, window_start, count, updated_at) "
                "VALUES ('upgrade-probe', now(), 1, now())"
            )
        )
        c.execute(
            text(
                "INSERT INTO audit_events (organization_id, actor_type, action, metadata) "
                "VALUES (:org, 'system', 'upgrade_probe', '{}'::jsonb)"
            ),
            {"org": org_id},
        )
        c.commit()
        assert c.execute(text("SELECT count(*) FROM audit_events WHERE action = 'upgrade_probe'")).scalar_one() == 1
    check_engine.dispose()


def test_downgrade_to_base_and_upgrade_roundtrip():
    """The migration is reversible and re-applies cleanly (run as the last test)."""

    from app.db import engine

    cfg = _cfg()
    engine.dispose()
    command.downgrade(cfg, "base")
    check_engine = create_engine(TEST_DATABASE_URL)
    with check_engine.connect() as c:
        tables = set(inspect(c).get_table_names())
        assert tables <= {"alembic_version"}, tables
    check_engine.dispose()

    command.upgrade(cfg, "head")
    check_engine = create_engine(TEST_DATABASE_URL)
    with check_engine.connect() as c:
        tables = set(inspect(c).get_table_names())
        assert EXPECTED_TABLES <= tables
        current = c.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        assert current == "0002_security_hardening"
    check_engine.dispose()

    # The re-created schema is usable.
    with SessionLocal() as s:
        assert s.execute(text("SELECT count(*) FROM organizations")).scalar_one() == 0
        s.execute(text("SELECT count(*) FROM ingestion_jobs")).scalar_one()
        s.execute(text("SELECT count(*) FROM rate_limit_buckets")).scalar_one()
        s.execute(text("SELECT count(*) FROM audit_events")).scalar_one()
