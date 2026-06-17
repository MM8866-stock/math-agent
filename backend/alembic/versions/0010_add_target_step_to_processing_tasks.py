"""add target step to processing tasks

Revision ID: 0010_add_target_step_to_processing_tasks
Revises: 0009_add_pipeline_stage_tracking
Create Date: 2026-06-18
"""

from alembic import op
import sqlalchemy as sa


revision = "0010_add_target_step_to_processing_tasks"
down_revision = "0009_add_pipeline_stage_tracking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("processing_tasks", sa.Column("target_step", sa.String(length=64), nullable=True))


def downgrade() -> None:
    op.drop_column("processing_tasks", "target_step")
