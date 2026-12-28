"""Add manual override source and actor columns to english_collocation_grades."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0100_english_manual_grade"
down_revision = "0099_learning_archive_handout"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "english_collocation_grades",
        sa.Column("source", sa.String(16), nullable=False, server_default="model"),
    )
    op.create_check_constraint(
        "ck_english_grade_source",
        "english_collocation_grades",
        "source IN ('model', 'manual')",
    )
    op.add_column(
        "english_collocation_grades",
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("english_collocation_grades", "updated_by")
    op.drop_constraint("ck_english_grade_source", "english_collocation_grades", type_="check")
    op.drop_column("english_collocation_grades", "source")
