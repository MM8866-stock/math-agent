"""Persist diagnostic reservation lease evidence for crash recovery.

Revision ID: 0030_diagnostic_reserved_lease
Revises: 0029_model_call_attempts
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0030_diagnostic_reserved_lease"
down_revision = "0029_model_call_attempts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL preserves fail-closed treatment for reservations created before this
    # migration: their original Redis lease cannot be reconstructed safely.
    """给 diagnostic_budget_attempts 增加 permit_lease_until 预留租约列及部分索引，支持崩溃后恢复（存量行留 NULL 保持失败关闭）。"""
    op.add_column(
        "diagnostic_budget_attempts",
        sa.Column("permit_lease_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_diagnostic_budget_attempts_reserved_lease",
        "diagnostic_budget_attempts",
        ["permit_lease_until"],
        postgresql_where=sa.text("state = 'reserved' AND permit_lease_until IS NOT NULL"),
    )


def downgrade() -> None:
    """删除预留租约索引与 permit_lease_until 列。"""
    op.drop_index(
        "ix_diagnostic_budget_attempts_reserved_lease",
        table_name="diagnostic_budget_attempts",
    )
    op.drop_column("diagnostic_budget_attempts", "permit_lease_until")
