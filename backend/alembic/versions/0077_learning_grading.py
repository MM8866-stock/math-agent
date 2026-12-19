"""Store private answer-sheet drafts and confirmed per-question diagnostics."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0077_learning_grading"
down_revision = "0076_learning"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "learning_gradings",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("student_id", sa.Uuid(), sa.ForeignKey("learning_students.id", ondelete="CASCADE"), nullable=False),
        sa.Column("exam_id", sa.Uuid(), sa.ForeignKey("learning_exams.id", ondelete="CASCADE")),
        sa.Column("paper_id", sa.Uuid(), sa.ForeignKey("papers.id", ondelete="SET NULL")),
        sa.Column("paper_title", sa.String(512)),
        sa.Column("paper_fingerprint", sa.String(64)),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("page_count", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(512)),
        sa.Column("items", JSONB(), nullable=False),
        sa.UniqueConstraint("student_id", "request_id", name="uq_learning_grading_request"),
        sa.UniqueConstraint("exam_id", name="uq_learning_grading_exam"),
        sa.CheckConstraint("status IN ('processing','ready','failed','confirmed')", name="ck_learning_grading_status"),
        sa.CheckConstraint("(status = 'confirmed') = (exam_id IS NOT NULL)", name="ck_learning_grading_exam"),
        sa.CheckConstraint("(status = 'failed') = (error IS NOT NULL)", name="ck_learning_grading_error"),
        sa.CheckConstraint("jsonb_typeof(items) = 'array' AND (jsonb_array_length(items) > 0) = "
                           "(status IN ('ready', 'confirmed'))", name="ck_learning_grading_items"),
    )
    op.create_index("idx_learning_grading_student", "learning_gradings", ["student_id", "created_at"])
    op.create_index("idx_learning_grading_paper", "learning_gradings", ["paper_id"])
    op.create_index("uq_learning_grading_active", "learning_gradings", ["student_id"],
                    unique=True, postgresql_where=sa.text("status = 'processing'"))


def downgrade() -> None:
    op.drop_table("learning_gradings")
