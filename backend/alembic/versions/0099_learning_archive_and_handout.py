"""Add archive page roles, completeness flags, date estimation, and review plan."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0099_learning_archive_handout"
down_revision = "0098_learning_sprint_v2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "learning_gradings",
        sa.Column("page_roles", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "learning_gradings",
        sa.Column("completeness", sa.String(20), nullable=False, server_default="complete"),
    )
    op.create_check_constraint(
        "ck_learning_grading_completeness",
        "learning_gradings",
        "completeness IN ('complete', 'partial_reference')",
    )
    op.add_column(
        "learning_gradings",
        sa.Column("date_estimated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.add_column(
        "learning_students",
        sa.Column("review_plan", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("learning_students", "review_plan")
    op.drop_column("learning_gradings", "date_estimated")
    op.drop_constraint("ck_learning_grading_completeness", "learning_gradings", type_="check")
    op.drop_column("learning_gradings", "completeness")
    op.drop_column("learning_gradings", "page_roles")
