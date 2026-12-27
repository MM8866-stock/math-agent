"""Add task binding, paper mode, redo fail counts, and shared sprint notes."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0098_learning_sprint_v2"
down_revision = "0097_learning_sprint_analytics"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "learning_students",
        sa.Column("sprint_note_shared", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "learning_tasks",
        sa.Column("source_mistakes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "learning_tasks",
        sa.Column(
            "composed_paper_id",
            sa.Uuid(),
            sa.ForeignKey("composed_papers.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "learning_gradings",
        sa.Column(
            "task_id",
            sa.Uuid(),
            sa.ForeignKey("learning_tasks.id", ondelete="SET NULL"),
            nullable=True,
        ),
    )
    op.add_column(
        "learning_gradings",
        sa.Column("paper_mode", sa.String(24), nullable=True),
    )
    op.create_check_constraint(
        "ck_learning_grading_paper_mode",
        "learning_gradings",
        "paper_mode IS NULL OR paper_mode IN ('full_shanghai', 'obj_drill', 'subj_drill', 'custom')",
    )
    op.add_column(
        "learning_mistake_marks",
        sa.Column("fail_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_learning_mistake_mark_fail_count",
        "learning_mistake_marks",
        "fail_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint("ck_learning_mistake_mark_fail_count", "learning_mistake_marks", type_="check")
    op.drop_column("learning_mistake_marks", "fail_count")
    op.drop_constraint("ck_learning_grading_paper_mode", "learning_gradings", type_="check")
    op.drop_column("learning_gradings", "paper_mode")
    op.drop_column("learning_gradings", "task_id")
    op.drop_column("learning_tasks", "composed_paper_id")
    op.drop_column("learning_tasks", "source_mistakes")
    op.drop_column("learning_students", "sprint_note_shared")
