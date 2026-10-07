"""add pipeline stage tracking

Revision ID: 0009_add_pipeline_stage_tracking
Revises: 0008_add_archived_parse_status
Create Date: 2026-06-18
"""

from alembic import op
import sqlalchemy as sa


revision = "0009_add_pipeline_stage_tracking"
down_revision = "0008_add_archived_parse_status"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 processing_tasks 增加 stages JSON 列，记录流水线阶段进度。"""
    op.add_column("processing_tasks", sa.Column("stages", sa.JSON(), nullable=True))


def downgrade() -> None:
    """删除 processing_tasks 的 stages 列。"""
    op.drop_column("processing_tasks", "stages")
