"""Add persistent diagnostic budgets and attempts.

Revision ID: 0028_diagnostic_budgets
Revises: 0027_publication_and_outbox
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0028_diagnostic_budgets"
down_revision = "0027_publication_and_outbox"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新建 diagnostic_budget_counters 与 diagnostic_budget_attempts 表及查询索引，持久化诊断预算与尝试记录。"""
    op.create_table(
        "diagnostic_budget_counters",
        sa.Column("budget_date", sa.Date(), nullable=False),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "reserved_units",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "charged_units",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("limit_units", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint(
            "budget_date",
            "subject_type",
            "subject_id",
            name="pk_diagnostic_budget_counters",
        ),
        sa.CheckConstraint(
            "subject_type IN ('global', 'actor')",
            name="ck_diagnostic_budget_counters_subject_type",
        ),
        sa.CheckConstraint(
            "reserved_units >= 0 AND charged_units >= 0 AND limit_units > 0",
            name="ck_diagnostic_budget_counters_units",
        ),
    )
    op.create_table(
        "diagnostic_budget_attempts",
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("logical_call_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("budget_date", sa.Date(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("reserved_units", sa.BigInteger(), nullable=False),
        sa.Column("charged_units", sa.BigInteger()),
        sa.Column(
            "state",
            sa.String(16),
            nullable=False,
            server_default="reserved",
        ),
        sa.Column("owner_token", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("receipt_hash", sa.String(64)),
        sa.Column("release_reason", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("dispatch_started_at", sa.DateTime(timezone=True)),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('reserved', 'dispatching', 'settled', 'unknown', 'released')",
            name="ck_diagnostic_budget_attempts_state",
        ),
        sa.CheckConstraint(
            "reserved_units > 0 AND (charged_units IS NULL OR charged_units >= 0)",
            name="ck_diagnostic_budget_attempts_units",
        ),
        sa.CheckConstraint(
            "char_length(request_hash) = 64",
            name="ck_diagnostic_budget_attempts_request_hash",
        ),
        sa.CheckConstraint(
            "receipt_hash IS NULL OR char_length(receipt_hash) = 64",
            name="ck_diagnostic_budget_attempts_receipt_hash",
        ),
        sa.CheckConstraint(
            "(state IN ('settled', 'unknown')) = (charged_units IS NOT NULL)",
            name="ck_diagnostic_budget_attempts_settlement",
        ),
        sa.CheckConstraint(
            "state NOT IN ('settled', 'unknown') OR receipt_hash IS NOT NULL",
            name="ck_diagnostic_budget_attempts_terminal_receipt",
        ),
        sa.CheckConstraint(
            "state <> 'released' OR release_reason IS NOT NULL",
            name="ck_diagnostic_budget_attempts_release_reason",
        ),
    )
    op.create_index(
        "ix_diagnostic_budget_attempts_actor_date",
        "diagnostic_budget_attempts",
        ["actor_id", "budget_date"],
    )
    op.create_index(
        "ix_diagnostic_budget_attempts_state_created",
        "diagnostic_budget_attempts",
        ["state", "created_at"],
    )


def downgrade() -> None:
    """删除两个诊断预算索引与两张诊断预算表。"""
    op.drop_index(
        "ix_diagnostic_budget_attempts_state_created",
        table_name="diagnostic_budget_attempts",
    )
    op.drop_index(
        "ix_diagnostic_budget_attempts_actor_date",
        table_name="diagnostic_budget_attempts",
    )
    op.drop_table("diagnostic_budget_attempts")
    op.drop_table("diagnostic_budget_counters")
