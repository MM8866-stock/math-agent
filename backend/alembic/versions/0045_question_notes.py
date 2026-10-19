"""独立保存候选题和正式题的原文备注；不推断或回填历史内容。"""

from alembic import op
import sqlalchemy as sa

revision = "0045_question_notes"
down_revision = "0044_question_review_retry"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("question_candidates", sa.Column("notes_text", sa.Text(), nullable=True))
    op.add_column("questions", sa.Column("notes_text", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("questions", "notes_text")
    op.drop_column("question_candidates", "notes_text")
