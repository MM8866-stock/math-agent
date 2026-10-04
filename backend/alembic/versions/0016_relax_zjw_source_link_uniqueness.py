"""relax zjw source and link uniqueness

Revision ID: 0016_zjw_relax_uniqueness
Revises: 0015_zjw_render_task_context
Create Date: 2026-07-06
"""

from alembic import op
import sqlalchemy as sa


revision = "0016_zjw_relax_uniqueness"
down_revision = "0015_zjw_render_task_context"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """把 zjw_source_questions 的外部 ID/无题号唯一索引与 zjw_question_draft_links 的草稿唯一索引放宽为普通索引。"""
    op.drop_index("uq_zjw_links_question", table_name="zjw_question_draft_links")
    op.create_index(
        "idx_zjw_links_question",
        "zjw_question_draft_links",
        ["tenant_id", "question_id"],
        unique=False,
        postgresql_where=sa.text("question_id IS NOT NULL"),
    )

    op.drop_index("uq_zjw_source_questions_external_id", table_name="zjw_source_questions")
    op.create_index(
        "idx_zjw_source_questions_external_id",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "source_version", "external_question_id"],
        unique=False,
        postgresql_where=sa.text("external_question_id IS NOT NULL"),
    )

    op.execute("DROP INDEX IF EXISTS uq_zjw_source_questions_no_dom")
    op.execute(
        "CREATE INDEX idx_zjw_source_questions_no_dom "
        "ON zjw_source_questions "
        "(tenant_id, paper_id, source_version, COALESCE(question_no, ''), dom_hash)"
    )


def downgrade() -> None:
    """恢复上述 zjw 源题与草稿关联的唯一索引。"""
    op.execute("DROP INDEX IF EXISTS idx_zjw_source_questions_no_dom")
    op.execute(
        "CREATE UNIQUE INDEX uq_zjw_source_questions_no_dom "
        "ON zjw_source_questions "
        "(tenant_id, paper_id, source_version, COALESCE(question_no, ''), dom_hash)"
    )

    op.drop_index("idx_zjw_source_questions_external_id", table_name="zjw_source_questions")
    op.create_index(
        "uq_zjw_source_questions_external_id",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "source_version", "external_question_id"],
        unique=True,
        postgresql_where=sa.text("external_question_id IS NOT NULL"),
    )

    op.drop_index("idx_zjw_links_question", table_name="zjw_question_draft_links")
    op.create_index(
        "uq_zjw_links_question",
        "zjw_question_draft_links",
        ["tenant_id", "question_id"],
        unique=True,
        postgresql_where=sa.text("question_id IS NOT NULL"),
    )
