"""Store the role of each question-local figure reference.

Existing unclassified references remain NULL; no speculative data backfill.

Revision ID: 0036_question_figure_role
Revises: 0035_region_pipeline
"""

from alembic import op
import sqlalchemy as sa

revision = "0036_question_figure_role"
down_revision = "0035_region_pipeline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 question_figure_references 增加 role 列及其取值校验约束。"""
    op.add_column("question_figure_references", sa.Column("role", sa.Text(), nullable=True))
    op.create_check_constraint(
        "ck_question_figure_references_role", "question_figure_references",
        "role IS NULL OR role IN ('stem', 'solution')",
    )


def downgrade() -> None:
    """删除 role 校验约束与 role 列。"""
    op.drop_constraint("ck_question_figure_references_role", "question_figure_references", type_="check")
    op.drop_column("question_figure_references", "role")
