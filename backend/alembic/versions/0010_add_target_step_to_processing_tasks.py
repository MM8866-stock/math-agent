"""add target step to processing tasks

Revision ID: 0010_target_step
Revises: 0009_add_pipeline_stage_tracking
Create Date: 2026-06-18
"""

from alembic import op
import sqlalchemy as sa


revision = "0010_target_step"
down_revision = "0009_add_pipeline_stage_tracking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 processing_tasks 增加 target_step 列，标记任务的目标阶段。"""
    op.add_column("processing_tasks", sa.Column("target_step", sa.String(length=64), nullable=True))


def downgrade() -> None:
    """删除 processing_tasks 的 target_step 列。"""
    op.drop_column("processing_tasks", "target_step")
