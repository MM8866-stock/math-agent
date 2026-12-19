"""Private learning profiles, exam records and follow-up tasks."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0076_learning"
down_revision = "0075_import_job_projections"
branch_labels = None
depends_on = None


def _record_columns():
    return (
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )


def upgrade() -> None:
    op.create_table(
        "learning_students",
        *_record_columns(),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("school", sa.String(120)),
        sa.Column("class_name", sa.String(80)),
        sa.Column("term", sa.String(80)),
        sa.Column("target_rate", sa.Numeric(5, 2), nullable=False),
        sa.CheckConstraint("target_rate BETWEEN 0 AND 100", name="ck_learning_student_target"),
    )
    op.create_index("idx_learning_students_owner", "learning_students", ["owner_id", "created_at"])
    op.create_table(
        "learning_exams",
        *_record_columns(),
        sa.Column("student_id", sa.Uuid(), sa.ForeignKey("learning_students.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("exam_date", sa.Date(), nullable=False),
        sa.Column("category", sa.String(40), nullable=False),
        sa.Column("class_rank", sa.Integer()),
        sa.Column("class_size", sa.Integer()),
        sa.Column("grade_rank", sa.Integer()),
        sa.Column("grade_size", sa.Integer()),
        sa.Column("scores", JSONB(), nullable=False),
        sa.Column("paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL")),
        sa.UniqueConstraint("student_id", "exam_date", "name", name="uq_learning_exam_student_date_name"),
        sa.CheckConstraint("jsonb_array_length(scores) BETWEEN 1 AND 30", name="ck_learning_exam_scores"),
    )
    op.create_index("idx_learning_exams_paper", "learning_exams", ["paper_id"])
    op.create_table(
        "learning_tasks",
        *_record_columns(),
        sa.Column("student_id", sa.Uuid(), sa.ForeignKey("learning_students.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("subject", sa.String(40)),
        sa.Column("due_date", sa.Date()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("review_correct", sa.Integer()),
        sa.Column("review_total", sa.Integer()),
        sa.CheckConstraint(
            "(status IN ('pending', 'done') AND review_total IS NULL AND review_correct IS NULL) OR "
            "(status = 'verified' AND review_total IS NOT NULL AND review_correct IS NOT NULL "
            "AND review_total > 0 AND review_correct BETWEEN 0 AND review_total)",
            name="ck_learning_task_review",
        ),
    )
    op.create_index("idx_learning_tasks_student", "learning_tasks", ["student_id", "due_date"])


def downgrade() -> None:
    op.drop_table("learning_tasks")
    op.drop_table("learning_exams")
    op.drop_table("learning_students")
