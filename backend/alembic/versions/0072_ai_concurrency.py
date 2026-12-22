"""Store optional per-paper AI concurrency overrides."""

import sqlalchemy as sa
from alembic import op

revision = "0072_ai_concurrency"
down_revision = "0071_textbook_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ai_concurrency_config",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("recognition_concurrency", sa.Integer(), nullable=True),
        sa.Column("review_concurrency", sa.Integer(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_ai_concurrency_singleton"),
        sa.CheckConstraint("recognition_concurrency BETWEEN 1 AND 12", name="ck_ai_concurrency_recognition"),
        sa.CheckConstraint("review_concurrency BETWEEN 1 AND 16", name="ck_ai_concurrency_review"),
    )


def downgrade() -> None:
    op.drop_table("ai_concurrency_config")
