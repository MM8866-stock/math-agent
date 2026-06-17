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
    op.add_column("processing_tasks", sa.Column("stages", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("processing_tasks", "stages")
