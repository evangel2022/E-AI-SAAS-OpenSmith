"""Security hardening: shared rate-limit buckets and append-only audit trail.

Revision ID: 0002_security_hardening
Revises: 0001_initial
Create Date: 2026-12-24

Design notes
------------
* ``rate_limit_buckets`` is a small fixed-window counter table.  The API
  increments counters with a single ``INSERT ... ON CONFLICT DO UPDATE`` so
  the limits work across multiple API instances and survive API restarts.
  Expired rows are removed in bounded batches by the rate limiter itself.
* ``audit_events`` is append-only from the application's point of view.  The
  FKs use ``ON DELETE SET NULL`` so deleting an organisation/user never
  cascades away the security history.  ``organization_id`` is nullable for
  events that cannot be attributed to an organisation (e.g. a failed login for
  an unknown email).
* Upgrading an existing v0.1.0 (0001_initial) database only creates new tables
  and indexes; no existing rows are touched.  Downgrade drops only the 0002
  objects, leaving the 0001 schema intact.
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0002_security_hardening"
down_revision = "0001_initial"
branch_labels = None
depends_on = None

JSONB = postgresql.JSONB(astext_type=sa.Text())
UUID = postgresql.UUID(as_uuid=True)
ACTOR_TYPES = "('user','api_key','system','anonymous')"


def _ts(name: str, *, nullable: bool = False):
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.text("now()"),
    )


def upgrade() -> None:
    # -- shared rate-limit counters ----------------------------------------
    op.create_table(
        "rate_limit_buckets",
        sa.Column("bucket_key", sa.String(length=255), nullable=False),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _ts("updated_at"),
        sa.CheckConstraint("count >= 0", name="ck_rate_limit_buckets_count_nonneg"),
        sa.PrimaryKeyConstraint("bucket_key", name="pk_rate_limit_buckets"),
    )
    op.create_index(
        "ix_rate_limit_buckets_window_start",
        "rate_limit_buckets",
        ["window_start"],
    )
    op.create_index(
        "ix_rate_limit_buckets_updated_at",
        "rate_limit_buckets",
        ["updated_at"],
    )

    # -- append-only audit trail -------------------------------------------
    op.create_table(
        "audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("organization_id", UUID, nullable=True),
        sa.Column("actor_user_id", UUID, nullable=True),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=True),
        sa.Column("target_id", sa.String(length=128), nullable=True),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column(
            "metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        _ts("created_at"),
        sa.CheckConstraint(
            f"actor_type IN {ACTOR_TYPES}", name="ck_audit_events_actor_type"
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["organizations.id"],
            name="fk_audit_events_organization",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["users.id"],
            name="fk_audit_events_actor_user",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_events"),
    )
    op.execute(
        "CREATE INDEX ix_audit_events_org_created ON audit_events "
        "(organization_id, created_at DESC, id DESC)"
    )
    op.execute(
        "CREATE INDEX ix_audit_events_org_action_created ON audit_events "
        "(organization_id, action, created_at DESC, id DESC)"
    )
    op.create_index("ix_audit_events_actor_user", "audit_events", ["actor_user_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_events_actor_user", table_name="audit_events")
    op.drop_index("ix_audit_events_org_action_created", table_name="audit_events")
    op.drop_index("ix_audit_events_org_created", table_name="audit_events")
    op.drop_table("audit_events")

    op.drop_index("ix_rate_limit_buckets_updated_at", table_name="rate_limit_buckets")
    op.drop_index("ix_rate_limit_buckets_window_start", table_name="rate_limit_buckets")
    op.drop_table("rate_limit_buckets")
