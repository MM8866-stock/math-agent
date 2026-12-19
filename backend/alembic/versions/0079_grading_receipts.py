"""Prevent re-submitting an already deleted answer sheet under its original request ID."""

import sqlalchemy as sa
from alembic import op

revision = "0079_grading_receipts"
down_revision = "0078_question_bank_scale_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "learning_grading_receipts",
        sa.Column("student_id", sa.Uuid(), sa.ForeignKey("learning_students.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("request_id", sa.Uuid(), primary_key=True),
    )
    op.execute("INSERT INTO learning_grading_receipts (student_id, request_id) "
               "SELECT student_id, request_id FROM learning_gradings WHERE page_count > 0")


def downgrade() -> None:
    op.drop_table("learning_grading_receipts")
