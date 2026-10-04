"""add zjw source question versions

Revision ID: 0013_zjw_question_versions
Revises: 0012_zjw_import_tables
Create Date: 2026-07-06
"""

from alembic import op
import sqlalchemy as sa


revision = "0013_zjw_question_versions"
down_revision = "0012_zjw_import_tables"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 zjw_source_questions 增加 source_version 列，并把外部 ID、题号顺序与无题号唯一约束改为按版本维度。"""
    op.drop_index("uq_zjw_source_questions_external_id", table_name="zjw_source_questions")
    op.drop_constraint(
        "uq_zjw_source_questions_order",
        "zjw_source_questions",
        type_="unique",
    )
    op.execute("DROP INDEX IF EXISTS uq_zjw_source_questions_no_dom")
    op.drop_index("idx_zjw_source_questions_no_norm", table_name="zjw_source_questions")

    op.add_column(
        "zjw_source_questions",
        sa.Column("source_version", sa.Integer(), server_default="1", nullable=False),
    )
    op.add_column(
        "zjw_source_questions",
        sa.Column("is_current", sa.Boolean(), server_default=sa.text("true"), nullable=False),
    )

    op.create_index(
        "uq_zjw_source_questions_external_id",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "source_version", "external_question_id"],
        unique=True,
        postgresql_where=sa.text("external_question_id IS NOT NULL"),
    )
    op.create_unique_constraint(
        "uq_zjw_source_questions_order",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "source_version", "source_order"],
    )
    op.create_index(
        "uq_zjw_source_questions_current_order",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "source_order"],
        unique=True,
        postgresql_where=sa.text("is_current = true"),
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_zjw_source_questions_no_dom "
        "ON zjw_source_questions "
        "(tenant_id, paper_id, source_version, COALESCE(question_no, ''), dom_hash)"
    )
    op.create_index(
        "idx_zjw_source_questions_no_norm",
        "zjw_source_questions",
        ["paper_id", "source_version", "question_no_norm"],
    )
    op.create_index(
        "idx_zjw_source_questions_current",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "is_current"],
    )


def downgrade() -> None:
    """删除 source_version 列并恢复原先的唯一索引与约束。"""
    op.drop_index("idx_zjw_source_questions_current", table_name="zjw_source_questions")
    op.drop_index("idx_zjw_source_questions_no_norm", table_name="zjw_source_questions")
    op.execute("DROP INDEX IF EXISTS uq_zjw_source_questions_no_dom")
    op.drop_index("uq_zjw_source_questions_current_order", table_name="zjw_source_questions")
    op.drop_constraint(
        "uq_zjw_source_questions_order",
        "zjw_source_questions",
        type_="unique",
    )
    op.drop_index("uq_zjw_source_questions_external_id", table_name="zjw_source_questions")

    op.drop_column("zjw_source_questions", "is_current")
    op.drop_column("zjw_source_questions", "source_version")

    op.create_index(
        "uq_zjw_source_questions_external_id",
        "zjw_source_questions",
        ["tenant_id", "source_site", "external_question_id"],
        unique=True,
        postgresql_where=sa.text("external_question_id IS NOT NULL"),
    )
    op.create_unique_constraint(
        "uq_zjw_source_questions_order",
        "zjw_source_questions",
        ["tenant_id", "paper_id", "source_order"],
    )
    op.execute(
        "CREATE UNIQUE INDEX uq_zjw_source_questions_no_dom "
        "ON zjw_source_questions (tenant_id, paper_id, COALESCE(question_no, ''), dom_hash)"
    )
    op.create_index(
        "idx_zjw_source_questions_no_norm",
        "zjw_source_questions",
        ["paper_id", "question_no_norm"],
    )
