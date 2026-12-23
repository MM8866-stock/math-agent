"""Let students sign in with a teacher-issued code and upload dated homework or tests."""

import sqlalchemy as sa
from alembic import op

revision = "0087_student_portal"
down_revision = "0086_english_collocations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("learning_students", sa.Column("access_code_hash", sa.String(64)))
    op.add_column("learning_students", sa.Column("access_version", sa.Integer(), nullable=False, server_default="0"))
    op.create_unique_constraint("uq_learning_student_access_code", "learning_students", ["access_code_hash"])
    op.add_column("learning_gradings", sa.Column("work_kind", sa.String(12)))
    op.add_column("learning_gradings", sa.Column("work_date", sa.Date()))
    op.add_column("learning_gradings", sa.Column("work_title", sa.String(120)))
    op.create_check_constraint(
        "ck_learning_grading_work", "learning_gradings",
        "(work_kind IS NULL AND work_date IS NULL AND work_title IS NULL) OR "
        "(work_kind IN ('homework', 'test') AND work_date IS NOT NULL AND paper_id IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint("ck_learning_grading_work", "learning_gradings", type_="check")
    op.drop_column("learning_gradings", "work_title")
    op.drop_column("learning_gradings", "work_date")
    op.drop_column("learning_gradings", "work_kind")
    op.drop_constraint("uq_learning_student_access_code", "learning_students", type_="unique")
    op.drop_column("learning_students", "access_version")
    op.drop_column("learning_students", "access_code_hash")
