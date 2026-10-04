"""add llm call logs

Revision ID: 0002_add_llm_call_logs
Revises: 0001_initial
Create Date: 2026-06-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID


revision: str = "0002_add_llm_call_logs"
down_revision: Union[str, None] = "0001_initial"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """新建 llm_call_logs 表，并建立按文件阶段、按任务的查询索引。"""
    op.create_table(
        "llm_call_logs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("file_id", UUID(as_uuid=True), sa.ForeignKey("files.id")),
        sa.Column("task_id", UUID(as_uuid=True), sa.ForeignKey("processing_tasks.id")),
        sa.Column("page_no", sa.Integer),
        sa.Column("stage", sa.String(64), nullable=False),
        sa.Column("model", sa.String(128)),
        sa.Column("prompt_version", sa.String(64)),
        sa.Column("provider_request_id", sa.String(128)),
        sa.Column("prompt_hash", sa.String(64)),
        sa.Column("prompt_chars", sa.Integer),
        sa.Column("status_code", sa.Integer),
        sa.Column("duration_ms", sa.Float),
        sa.Column("prompt_tokens", sa.Integer),
        sa.Column("completion_tokens", sa.Integer),
        sa.Column("total_tokens", sa.Integer),
        sa.Column("cached_tokens", sa.Integer),
        sa.Column("usage_json", JSONB),
        sa.Column("error_message", sa.Text),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_llm_call_logs_file_stage",
        "llm_call_logs",
        ["file_id", "stage", "created_at"],
    )
    op.create_index(
        "idx_llm_call_logs_task",
        "llm_call_logs",
        ["task_id", "created_at"],
    )


def downgrade() -> None:
    """删除 llm_call_logs 的两个索引与表本身。"""
    op.drop_index("idx_llm_call_logs_task", table_name="llm_call_logs")
    op.drop_index("idx_llm_call_logs_file_stage", table_name="llm_call_logs")
    op.drop_table("llm_call_logs")
