"""add ingestion status and metadata suggestions

Revision ID: 0004_ingestion_status
Revises: 0003_add_classification_taxonomy
Create Date: 2026-06-07

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import ENUM, JSONB, UUID


revision: str = "0004_ingestion_status"
down_revision: Union[str, None] = "0003_add_classification_taxonomy"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


content_status_enum = sa.Enum(
    "pending",
    "needs_review",
    "ready",
    "rejected",
    "published",
    name="content_status_enum",
)
metadata_status_enum = sa.Enum(
    "pending",
    "suggested",
    "confirmed",
    "skipped",
    "failed",
    name="metadata_status_enum",
)
metadata_suggestion_status_enum = sa.Enum(
    "active",
    "accepted",
    "rejected",
    "superseded",
    name="metadata_suggestion_status_enum",
)


def upgrade() -> None:
    """给 question_drafts、questions 增加内容/元数据状态列并按既有 review_status、classification_status 回填，同时新建 question_metadata_suggestions 表。"""
    bind = op.get_bind()
    content_status_enum.create(bind, checkfirst=True)
    metadata_status_enum.create(bind, checkfirst=True)
    metadata_suggestion_status_enum.create(bind, checkfirst=True)

    op.add_column(
        "question_drafts",
        sa.Column("content_status", content_status_enum, nullable=False, server_default="pending"),
    )
    op.add_column(
        "question_drafts",
        sa.Column("metadata_status", metadata_status_enum, nullable=False, server_default="pending"),
    )
    op.add_column(
        "questions",
        sa.Column("content_status", content_status_enum),
    )
    op.add_column(
        "questions",
        sa.Column("metadata_status", metadata_status_enum),
    )

    op.execute(
        """
        UPDATE question_drafts
        SET content_status = CASE
            WHEN review_status = 'published' THEN 'published'::content_status_enum
            WHEN review_status = 'rejected' THEN 'rejected'::content_status_enum
            WHEN review_status = 'corrected' THEN 'ready'::content_status_enum
            ELSE 'pending'::content_status_enum
        END
        """
    )
    op.execute(
        """
        UPDATE question_drafts
        SET metadata_status = CASE classification_status::text
            WHEN 'suggested' THEN 'suggested'::metadata_status_enum
            WHEN 'confirmed' THEN 'confirmed'::metadata_status_enum
            WHEN 'skipped' THEN 'skipped'::metadata_status_enum
            WHEN 'failed' THEN 'failed'::metadata_status_enum
            ELSE 'pending'::metadata_status_enum
        END
        """
    )
    op.execute("UPDATE questions SET content_status = 'published'::content_status_enum")
    op.execute(
        """
        UPDATE questions
        SET metadata_status = CASE classification_status
            WHEN 'suggested' THEN 'suggested'::metadata_status_enum
            WHEN 'confirmed' THEN 'confirmed'::metadata_status_enum
            WHEN 'skipped' THEN 'skipped'::metadata_status_enum
            WHEN 'failed' THEN 'failed'::metadata_status_enum
            ELSE NULL
        END
        """
    )

    op.create_table(
        "question_metadata_suggestions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "draft_id",
            UUID(as_uuid=True),
            sa.ForeignKey("question_drafts.id", ondelete="CASCADE"),
        ),
        sa.Column(
            "question_id",
            UUID(as_uuid=True),
            sa.ForeignKey("questions.id", ondelete="CASCADE"),
        ),
        sa.Column("source", sa.String(32), nullable=False, server_default="llm"),
        sa.Column("model", sa.String(128)),
        sa.Column("prompt_version", sa.String(64)),
        sa.Column("primary_topic_id", UUID(as_uuid=True), sa.ForeignKey("topics.id")),
        sa.Column("knowledge_points", JSONB),
        sa.Column("difficulty", sa.Integer),
        sa.Column("difficulty_score", sa.Integer),
        sa.Column("difficulty_label", sa.String(64)),
        sa.Column("difficulty_meta", JSONB),
        sa.Column("difficulty_rubric_id", UUID(as_uuid=True), sa.ForeignKey("difficulty_rubrics.id")),
        sa.Column("confidence", sa.Float),
        sa.Column("evidence", JSONB),
        sa.Column("raw_output", JSONB),
        sa.Column("error_message", sa.Text),
        sa.Column(
            "status",
            ENUM(
                "active",
                "accepted",
                "rejected",
                "superseded",
                name="metadata_suggestion_status_enum",
                create_type=False,
            ),
            nullable=False,
            server_default="active",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "idx_metadata_suggestions_draft_status",
        "question_metadata_suggestions",
        ["draft_id", "status"],
    )
    op.create_index(
        "idx_metadata_suggestions_question_status",
        "question_metadata_suggestions",
        ["question_id", "status"],
    )
    op.create_index(
        "idx_metadata_suggestions_created",
        "question_metadata_suggestions",
        ["created_at"],
    )


def downgrade() -> None:
    """删除 question_metadata_suggestions 表及其索引，并移除两表新增的状态列。"""
    op.drop_index("idx_metadata_suggestions_created", table_name="question_metadata_suggestions")
    op.drop_index("idx_metadata_suggestions_question_status", table_name="question_metadata_suggestions")
    op.drop_index("idx_metadata_suggestions_draft_status", table_name="question_metadata_suggestions")
    op.drop_table("question_metadata_suggestions")

    op.drop_column("questions", "metadata_status")
    op.drop_column("questions", "content_status")
    op.drop_column("question_drafts", "metadata_status")
    op.drop_column("question_drafts", "content_status")

    metadata_suggestion_status_enum.drop(op.get_bind(), checkfirst=True)
    metadata_status_enum.drop(op.get_bind(), checkfirst=True)
    content_status_enum.drop(op.get_bind(), checkfirst=True)
