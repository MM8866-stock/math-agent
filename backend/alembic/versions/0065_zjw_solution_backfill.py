"""Add zjw_solution_backfill_config and zjw_solution_backfill_runs tables."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0065_zjw_solution_backfill"
down_revision = "0064_question_analysis_key_point"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "zjw_solution_backfill_config",
        sa.Column("id", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("daily_limit", sa.Integer(), server_default=sa.text("1000"), nullable=False),
        sa.Column("min_interval_seconds", sa.Integer(), server_default=sa.text("25"), nullable=False),
        sa.Column("max_interval_seconds", sa.Integer(), server_default=sa.text("45"), nullable=False),
        sa.Column("cooldown_hours", sa.Integer(), server_default=sa.text("24"), nullable=False),
        sa.Column("circuit_state", sa.String(length=32), server_default=sa.text("'closed'"), nullable=False),
        sa.Column("circuit_opened_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("circuit_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("circuit_reason", sa.Text(), nullable=True),
        sa.Column("last_fetch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_zjw_backfill_config_singleton"),
        sa.CheckConstraint("daily_limit >= 1 AND daily_limit <= 1000", name="ck_zjw_backfill_config_daily_limit"),
        sa.CheckConstraint(
            "min_interval_seconds >= 5 AND min_interval_seconds <= 600",
            name="ck_zjw_backfill_config_min_interval",
        ),
        sa.CheckConstraint(
            "max_interval_seconds >= min_interval_seconds AND max_interval_seconds <= 900",
            name="ck_zjw_backfill_config_max_interval",
        ),
        sa.CheckConstraint("cooldown_hours >= 1 AND cooldown_hours <= 72", name="ck_zjw_backfill_config_cooldown"),
        sa.CheckConstraint(
            "circuit_state IN ('closed', 'open_rate_limited', 'open_auth_required')",
            name="ck_zjw_backfill_config_circuit",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(sa.text("INSERT INTO zjw_solution_backfill_config (id, enabled) VALUES (1, false)"))

    op.create_table(
        "zjw_solution_backfill_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("candidate_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("import_job_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("question_key", sa.String(length=64), nullable=False),
        sa.Column("quota_date", sa.Date(), nullable=False),
        sa.Column("counted_against_quota", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('running', 'succeeded', 'rate_limited', 'auth_required', 'failed', 'skipped')",
            name="ck_zjw_backfill_runs_status",
        ),
        sa.ForeignKeyConstraint(["candidate_id"], ["question_candidates.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["import_job_id"], ["import_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["question_id"], ["questions.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_zjw_backfill_global_running",
        "zjw_solution_backfill_runs",
        [sa.text("(1)")],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "idx_zjw_backfill_runs_quota",
        "zjw_solution_backfill_runs",
        ["quota_date", "counted_against_quota"],
        unique=False,
    )
    op.create_index(
        "idx_zjw_backfill_runs_candidate_status",
        "zjw_solution_backfill_runs",
        ["candidate_id", "status", "started_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("idx_zjw_backfill_runs_candidate_status", table_name="zjw_solution_backfill_runs")
    op.drop_index("idx_zjw_backfill_runs_quota", table_name="zjw_solution_backfill_runs")
    op.drop_index("uq_zjw_backfill_global_running", table_name="zjw_solution_backfill_runs")
    op.drop_table("zjw_solution_backfill_runs")
    op.drop_table("zjw_solution_backfill_config")
