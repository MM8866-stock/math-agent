"""add zjw render task context

Revision ID: 0015_zjw_render_task_context
Revises: 0014_zjw_version_provenance
Create Date: 2026-07-06
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0015_zjw_render_task_context"
down_revision = "0014_zjw_version_provenance"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 zjw_paper_renders 增加 processing_task_id 列、外键与索引，记录渲染所属的处理任务。"""
    op.add_column(
        "zjw_paper_renders",
        sa.Column("processing_task_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_zjw_renders_processing_task_id",
        "zjw_paper_renders",
        "processing_tasks",
        ["processing_task_id"],
        ["id"],
    )
    op.create_index(
        "idx_zjw_renders_task",
        "zjw_paper_renders",
        ["tenant_id", "processing_task_id"],
    )


def downgrade() -> None:
    """删除 zjw_paper_renders 的任务列、外键与索引。"""
    op.drop_index("idx_zjw_renders_task", table_name="zjw_paper_renders")
    op.drop_constraint(
        "fk_zjw_renders_processing_task_id",
        "zjw_paper_renders",
        type_="foreignkey",
    )
    op.drop_column("zjw_paper_renders", "processing_task_id")
