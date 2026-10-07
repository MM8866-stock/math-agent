"""add ingestion issue tracking

Revision ID: 0005_ingestion_issues
Revises: 0004_ingestion_status
Create Date: 2026-06-08

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID


revision: str = "0005_ingestion_issues"
down_revision: Union[str, None] = "0004_ingestion_status"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


issue_severity_enum = sa.Enum(
    "info",
    "warning",
    "error",
    name="ingestion_issue_severity_enum",
)
issue_status_enum = sa.Enum(
    "open",
    "resolved",
    "ignored",
    name="ingestion_issue_status_enum",
)


def upgrade() -> None:
    """新建 question_ingestion_issues 表及按文件阶段、草稿状态、问题类型的索引。"""
    bind = op.get_bind()
    issue_severity_enum.create(bind, checkfirst=True)
    issue_status_enum.create(bind, checkfirst=True)

    op.create_table(
        "question_ingestion_issues",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "file_id",
            UUID(as_uuid=True),
            sa.ForeignKey("files.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "draft_id",
            UUID(as_uuid=True),
            sa.ForeignKey("question_drafts.id", ondelete="CASCADE"),
        ),
        sa.Column("stage", sa.String(32), nullable=False),
        sa.Column("issue_type", sa.String(64), nullable=False),
        sa.Column(
            "severity",
            ENUM(
                "info",
                "warning",
                "error",
                name="ingestion_issue_severity_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="warning",
        ),
        sa.Column("message", sa.Text, nullable=False),
        sa.Column("details", JSONB),
        sa.Column(
            "status",
            ENUM(
                "open",
                "resolved",
                "ignored",
                name="ingestion_issue_status_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="open",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "idx_ingestion_issues_file_stage",
        "question_ingestion_issues",
        ["file_id", "stage"],
    )
    op.create_index(
        "idx_ingestion_issues_draft_status",
        "question_ingestion_issues",
        ["draft_id", "status"],
    )
    op.create_index(
        "idx_ingestion_issues_type",
        "question_ingestion_issues",
        ["issue_type"],
    )


def downgrade() -> None:
    """删除 question_ingestion_issues 的三个索引与表本身。"""
    op.drop_index("idx_ingestion_issues_type", table_name="question_ingestion_issues")
    op.drop_index("idx_ingestion_issues_draft_status", table_name="question_ingestion_issues")
    op.drop_index("idx_ingestion_issues_file_stage", table_name="question_ingestion_issues")
    op.drop_table("question_ingestion_issues")
    issue_status_enum.drop(op.get_bind(), checkfirst=True)
    issue_severity_enum.drop(op.get_bind(), checkfirst=True)
