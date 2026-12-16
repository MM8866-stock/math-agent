"""Keep superseded formal questions as direct aliases of the current question."""

import sqlalchemy as sa
from alembic import op

revision = "0073_question_merge"
down_revision = "0072_ai_concurrency"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("questions", sa.Column("merged_into_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "fk_questions_merged_into", "questions", "questions", ["merged_into_id"], ["id"], ondelete="RESTRICT",
    )
    op.create_check_constraint("ck_questions_no_self_merge", "questions", "merged_into_id <> id")
    op.create_index("idx_questions_merged_into", "questions", ["merged_into_id"])


def downgrade() -> None:
    # Dropping a live alias would make archived questions visible again and lose the source mapping.
    op.execute("LOCK TABLE questions IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT FROM questions WHERE merged_into_id IS NOT NULL)")):
        raise RuntimeError("请先恢复归并前的题目与试卷关联，再撤销题目归并迁移")
    op.drop_index("idx_questions_merged_into", table_name="questions")
    op.drop_constraint("ck_questions_no_self_merge", "questions", type_="check")
    op.drop_constraint("fk_questions_merged_into", "questions", type_="foreignkey")
    op.drop_column("questions", "merged_into_id")
