"""Store the option label of each question-local stem figure reference.

Existing references remain NULL; pure-image options bind their figure
explicitly and no speculative data is backfilled.

Revision ID: 0041_figure_option_label
Revises: 0040_process_policies
"""

from alembic import op
import sqlalchemy as sa

revision = "0041_figure_option_label"
down_revision = "0040_process_policies"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 question_figure_references 增加可空 option_label 列及其约束。"""
    op.add_column(
        "question_figure_references",
        sa.Column("option_label", sa.Text(), nullable=True),
    )
    op.create_check_constraint(
        "ck_question_figure_references_option_label",
        "question_figure_references",
        "option_label IS NULL OR option_label IN ('A','B','C','D','E','F','G','H')",
    )
    op.create_check_constraint(
        "ck_question_figure_references_option_label_stem",
        "question_figure_references",
        "option_label IS NULL OR (role IS NOT NULL AND role = 'stem')",
    )


def downgrade() -> None:
    """删除 option_label 约束与列；旧行不做回填，回退可逆。"""
    op.drop_constraint(
        "ck_question_figure_references_option_label_stem",
        "question_figure_references",
        type_="check",
    )
    op.drop_constraint(
        "ck_question_figure_references_option_label",
        "question_figure_references",
        type_="check",
    )
    op.drop_column("question_figure_references", "option_label")
