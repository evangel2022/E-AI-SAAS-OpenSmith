"""Initial OpenSmith schema (data format version 1).

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-24

Design notes
------------
* Project isolation is enforced with composite foreign keys such as
  ``runs(project_id, trace_id) -> traces(project_id, id)`` so a row from one
  project can never reference a row from another project.
* ``runs.parent_run_id`` deliberately has **no** self-FK: a child run may be
  persisted before its parent arrives (docs/API.md §3.3).  The parent link is
  resolved logically by queries and the trace tree.  For the same reason
  ``traces.root_run_id`` is a derived pointer without an FK (it is always
  recomputed from the trace's runs; ``traces`` is created before its first run
  can be inserted).
* Every other relationship is enforced: runs -> traces (cascade), runs ->
  threads (restrict), traces -> threads (restrict), feedback -> runs and
  traces (cascade), api_keys -> projects (cascade), api_keys.rotated_from_id
  -> api_keys (set null), projects -> workspaces/organizations (cascade).
* JSONB is used for all payload fields.  Sensitive data is redacted before it
  reaches ``ingestion_jobs.payload``; job payloads are cleared on completion.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)

RUN_TYPES = "('llm','tool','agent','chain','retriever','embedding','reranker','custom')"
RUN_STATUSES = "('pending','running','succeeded','failed','cancelled','interrupted')"
TRACE_STATUSES = "('running','succeeded','failed','cancelled','interrupted')"
SOURCES = "('sdk','api','otlp')"
FEEDBACK_SOURCES = "('user','human','programmatic')"
ROLES = "('owner','admin','member')"
PROJECT_STATUSES = "('active','archived')"
API_KEY_STATUSES = "('active','revoked')"
JOB_OPS = "('create','update','end')"
JOB_STATUSES = "('queued','processing','succeeded','dead_letter')"

ZERO_TOKENS = (
    "'{\"input_tokens\": 0, \"output_tokens\": 0, \"total_tokens\": 0, "
    "\"cached_tokens\": 0, \"reasoning_tokens\": 0}'::jsonb"
)


def _ts(name: str, *, nullable: bool = False):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.text("now()"),
    )


def upgrade() -> None:
    # -- identity / tenancy -------------------------------------------------
    op.create_table(
        "organizations",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("slug", name="uq_organizations_slug"),
    )

    op.create_table(
        "workspaces",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("organization_id", "slug", name="uq_workspaces_org_slug"),
        sa.UniqueConstraint("id", "organization_id", name="uq_workspaces_id_org"),
    )
    op.create_index("ix_workspaces_organization_id", "workspaces", ["organization_id"])

    op.create_table(
        "users",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("is_instance_admin", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "memberships",
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(f"role IN {ROLES}", name="ck_memberships_role"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])

    op.create_table(
        "user_sessions",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("user_id", UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("csrf_token_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_agent", sa.String(300), nullable=True),
        sa.UniqueConstraint("token_hash", name="uq_user_sessions_token_hash"),
    )
    op.create_index("ix_user_sessions_user_id", "user_sessions", ["user_id"])
    op.create_index("ix_user_sessions_expires_at", "user_sessions", ["expires_at"])

    # -- projects / API keys ------------------------------------------------
    op.create_table(
        "projects",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("workspace_id", UUID, nullable=False),
        sa.Column("organization_id", UUID, sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("slug", sa.String(80), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("retention_days", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(
            ["workspace_id", "organization_id"],
            ["workspaces.id", "workspaces.organization_id"],
            name="fk_projects_workspace_org",
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("slug", name="uq_projects_slug"),
        sa.CheckConstraint(f"status IN {PROJECT_STATUSES}", name="ck_projects_status"),
        sa.CheckConstraint(
            "retention_days IS NULL OR (retention_days >= 1 AND retention_days <= 3650)",
            name="ck_projects_retention_days",
        ),
    )
    op.create_index("ix_projects_organization_id", "projects", ["organization_id"])
    op.create_index("ix_projects_workspace_id", "projects", ["workspace_id"])

    op.create_table(
        "api_keys",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("prefix", sa.String(32), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("scopes", JSONB, nullable=False, server_default=sa.text("'[\"ingest\"]'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'active'")),
        sa.Column("rotated_from_id", UUID, nullable=True),
        sa.Column("created_by_user_id", UUID, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
        sa.ForeignKeyConstraint(["rotated_from_id"], ["api_keys.id"], name="fk_api_keys_rotated_from", ondelete="SET NULL"),
        sa.CheckConstraint(f"status IN {API_KEY_STATUSES}", name="ck_api_keys_status"),
    )
    op.create_index("ix_api_keys_project_id", "api_keys", ["project_id"])
    op.create_index("ix_api_keys_project_created", "api_keys", ["project_id", "created_at"])

    # -- threads / traces / runs / feedback ---------------------------------
    op.create_table(
        "threads",
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("title", sa.Text(), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("last_activity_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_threads_project_activity", "threads", ["project_id", "last_activity_at"])

    op.create_table(
        "traces",
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("root_run_id", sa.String(64), nullable=True),
        sa.Column("name", sa.String(255), nullable=False, server_default=sa.text("'Untitled trace'")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'running'")),
        sa.Column("thread_id", sa.String(128), nullable=True),
        sa.Column("tags", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(f"status IN {TRACE_STATUSES}", name="ck_traces_status"),
        sa.ForeignKeyConstraint(
            ["project_id", "thread_id"],
            ["threads.project_id", "threads.id"],
            name="fk_traces_thread",
            ondelete="RESTRICT",
        ),
    )
    op.execute(
        "CREATE INDEX ix_traces_project_start_desc ON traces (project_id, start_time DESC, id DESC)"
    )
    op.create_index("ix_traces_project_status", "traces", ["project_id", "status"])
    op.create_index("ix_traces_project_thread", "traces", ["project_id", "thread_id"])

    op.create_table(
        "runs",
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("parent_run_id", sa.String(64), nullable=True),
        sa.Column("thread_id", sa.String(128), nullable=True),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("run_type", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'running'")),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=True),
        sa.Column("inputs", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("outputs", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("error", JSONB, nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("tags", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("events", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("model", sa.String(128), nullable=True),
        sa.Column("provider", sa.String(64), nullable=True),
        sa.Column("token_usage", JSONB, nullable=False, server_default=sa.text(ZERO_TOKENS)),
        sa.Column("cost_estimate", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("source", sa.String(8), nullable=False, server_default=sa.text("'sdk'")),
        # Highest ingestion-job seq applied to this run (0 = created only).
        # Makes concurrent/reordered processing converge to enqueue order:
        # a job with seq < last_job_seq is stale and cannot overwrite newer data.
        sa.Column("last_job_seq", sa.BigInteger(), nullable=True, server_default=sa.text("0")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(f"run_type IN {RUN_TYPES}", name="ck_runs_run_type"),
        sa.CheckConstraint(f"status IN {RUN_STATUSES}", name="ck_runs_status"),
        sa.CheckConstraint(f"source IN {SOURCES}", name="ck_runs_source"),
        sa.ForeignKeyConstraint(
            ["project_id", "trace_id"], ["traces.project_id", "traces.id"],
            name="fk_runs_trace", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "thread_id"], ["threads.project_id", "threads.id"],
            name="fk_runs_thread", ondelete="RESTRICT",
        ),
    )
    op.execute(
        "CREATE INDEX ix_runs_project_start_desc ON runs (project_id, start_time DESC, id DESC)"
    )
    op.create_index("ix_runs_project_trace", "runs", ["project_id", "trace_id"])
    op.create_index("ix_runs_project_parent", "runs", ["project_id", "parent_run_id"])
    op.create_index("ix_runs_project_thread", "runs", ["project_id", "thread_id"])
    op.create_index("ix_runs_project_status", "runs", ["project_id", "status"])
    op.create_index("ix_runs_project_run_type", "runs", ["project_id", "run_type"])
    op.create_index("ix_runs_project_name", "runs", ["project_id", "name"])
    op.create_index("ix_runs_project_model", "runs", ["project_id", "model"])
    op.create_index("ix_runs_project_created", "runs", ["project_id", "created_at"])
    op.execute(
        "CREATE INDEX ix_runs_active_start ON runs (start_time) "
        "WHERE status IN ('pending', 'running')"
    )

    op.create_table(
        "feedback",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("key", sa.String(100), nullable=False, server_default=sa.text("'quality'")),
        sa.Column("score", sa.Double(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("source", sa.String(16), nullable=False, server_default=sa.text("'user'")),
        sa.Column("created_by_user_id", UUID, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by_label", sa.String(120), nullable=True),
        sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("idempotency_key", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(f"source IN {FEEDBACK_SOURCES}", name="ck_feedback_source"),
        sa.ForeignKeyConstraint(
            ["project_id", "run_id"], ["runs.project_id", "runs.id"],
            name="fk_feedback_run", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "trace_id"], ["traces.project_id", "traces.id"],
            name="fk_feedback_trace", ondelete="CASCADE",
        ),
    )
    op.create_index("ix_feedback_project_run", "feedback", ["project_id", "run_id"])
    op.create_index("ix_feedback_project_trace", "feedback", ["project_id", "trace_id"])
    op.create_index("ix_feedback_project_created", "feedback", ["project_id", "created_at"])
    op.execute(
        "CREATE UNIQUE INDEX uq_feedback_project_idempotency ON feedback (project_id, idempotency_key) "
        "WHERE idempotency_key IS NOT NULL"
    )

    # -- durable ingestion queue --------------------------------------------
    op.create_table(
        "ingestion_jobs",
        sa.Column("id", UUID, primary_key=True),
        # Monotonic insertion sequence: deterministic FIFO ordering for jobs
        # and per-run ordering of create -> update -> end.
        sa.Column("seq", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("batch_id", UUID, nullable=True),
        sa.Column("event_id", sa.String(200), nullable=True),
        sa.Column("op", sa.String(16), nullable=False),
        sa.Column("run_id", sa.String(64), nullable=False),
        sa.Column("trace_id", sa.String(32), nullable=True),
        sa.Column("payload", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'queued'")),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("8")),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_by", sa.String(128), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(f"op IN {JOB_OPS}", name="ck_ingestion_jobs_op"),
        sa.CheckConstraint(f"status IN {JOB_STATUSES}", name="ck_ingestion_jobs_status"),
        sa.UniqueConstraint("seq", name="uq_ingestion_jobs_seq"),
    )
    op.create_index("ix_ingestion_jobs_status_available", "ingestion_jobs", ["status", "available_at"])
    op.create_index("ix_ingestion_jobs_status_locked", "ingestion_jobs", ["status", "locked_at"])
    op.create_index("ix_ingestion_jobs_project_run", "ingestion_jobs", ["project_id", "run_id"])
    op.create_index("ix_ingestion_jobs_project_run_seq", "ingestion_jobs", ["project_id", "run_id", "seq"])
    op.create_index("ix_ingestion_jobs_project_created", "ingestion_jobs", ["project_id", "created_at"])
    op.create_index("ix_ingestion_jobs_created", "ingestion_jobs", ["created_at"])
    op.execute(
        "CREATE UNIQUE INDEX uq_ingestion_jobs_project_event ON ingestion_jobs (project_id, event_id) "
        "WHERE event_id IS NOT NULL"
    )

    op.create_table(
        "ingestion_batches",
        sa.Column("id", UUID, primary_key=True),
        sa.Column("project_id", UUID, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("batch_id", UUID, nullable=False),
        sa.Column("data_format_version", sa.String(8), nullable=False, server_default=sa.text("'1'")),
        sa.Column("response", JSONB, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.UniqueConstraint("project_id", "batch_id", name="uq_ingestion_batches_project_batch"),
    )
    op.create_index("ix_ingestion_batches_project_created", "ingestion_batches", ["project_id", "created_at"])
    op.create_index("ix_ingestion_batches_created", "ingestion_batches", ["created_at"])

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_id", sa.String(128), primary_key=True),
        sa.Column("hostname", sa.String(255), nullable=True),
        sa.Column("pid", sa.Integer(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("info", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    op.create_index("ix_worker_heartbeats_last", "worker_heartbeats", ["last_heartbeat_at"])


def downgrade() -> None:
    op.drop_table("worker_heartbeats")
    op.drop_table("ingestion_batches")
    op.drop_table("ingestion_jobs")
    op.drop_table("feedback")
    op.drop_table("runs")
    op.drop_table("traces")
    op.drop_table("threads")
    op.drop_table("api_keys")
    op.drop_table("projects")
    op.drop_table("user_sessions")
    op.drop_table("memberships")
    op.drop_table("users")
    op.drop_table("workspaces")
    op.drop_table("organizations")
