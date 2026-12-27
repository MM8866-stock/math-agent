"""Add mastery status to mistake marks and sprint note to students."""

import sqlalchemy as sa
from alembic import op

revision = "0097_learning_sprint_analytics"
down_revision = "0096_english_rank_counts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "learning_mistake_marks",
        sa.Column("status", sa.String(16), nullable=False, server_default="corrected"),
    )
    op.create_check_constraint(
        "ck_learning_mistake_mark_status",
        "learning_mistake_marks",
        "status IN ('corrected', 'mastered')",
    )
    op.add_column(
        "learning_students",
        sa.Column("sprint_note", sa.String(1000), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("learning_students", "sprint_note")
    op.drop_constraint("ck_learning_mistake_mark_status", "learning_mistake_marks", type_="check")
    op.drop_column("learning_mistake_marks", "status")
