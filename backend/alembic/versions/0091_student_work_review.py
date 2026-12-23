"""Store student photos for teacher-triggered grading, then publish or return the result."""

import sqlalchemy as sa
from alembic import op

revision = "0091_student_work_review"
down_revision = "0090_english_syntax_categories"
branch_labels = None
depends_on = None

_STATUS_OLD = "status IN ('processing','ready','failed','confirmed')"
_STATUS_NEW = "status IN ('uploading','submitted','queued','processing','ready','failed','returned','confirmed')"
_CHECKS = {
    "ck_learning_grading_student_state":
        "status NOT IN ('uploading','submitted','queued','returned') OR work_kind IS NOT NULL",
    "ck_learning_grading_started": "status <> 'processing' OR started_at IS NOT NULL",
    "ck_learning_grading_published":
        "published_at IS NULL OR (work_kind IS NOT NULL AND status IN ('ready','confirmed'))",
    "ck_learning_grading_returned": "(status = 'returned') = (return_note IS NOT NULL)",
}


def upgrade() -> None:
    op.add_column("learning_gradings", sa.Column("started_at", sa.DateTime(timezone=True)))
    op.add_column("learning_gradings", sa.Column("published_at", sa.DateTime(timezone=True)))
    op.add_column("learning_gradings", sa.Column("return_note", sa.String(300)))
    op.execute("UPDATE learning_gradings SET started_at = created_at")
    op.drop_constraint("ck_learning_grading_status", "learning_gradings", type_="check")
    op.create_check_constraint("ck_learning_grading_status", "learning_gradings", _STATUS_NEW)
    for name, condition in _CHECKS.items():
        op.create_check_constraint(name, "learning_gradings", condition)
    op.create_index("idx_learning_grading_queue", "learning_gradings", ["student_id", "created_at"],
                    postgresql_where=sa.text("status = 'queued'"))


def downgrade() -> None:
    op.drop_index("idx_learning_grading_queue", "learning_gradings")
    op.execute("DELETE FROM learning_gradings WHERE status IN ('uploading','submitted','queued','returned')")
    for name in _CHECKS:
        op.drop_constraint(name, "learning_gradings", type_="check")
    op.drop_constraint("ck_learning_grading_status", "learning_gradings", type_="check")
    op.create_check_constraint("ck_learning_grading_status", "learning_gradings", _STATUS_OLD)
    op.drop_column("learning_gradings", "return_note")
    op.drop_column("learning_gradings", "published_at")
    op.drop_column("learning_gradings", "started_at")
