"""Add analysis_text and key_point_text columns to question_candidates and questions."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0064_question_analysis_key_point"
down_revision = "0063_question_solution_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("question_candidates", sa.Column("analysis_text", sa.Text(), nullable=True))
    op.add_column("question_candidates", sa.Column("key_point_text", sa.Text(), nullable=True))
    op.add_column("questions", sa.Column("analysis_text", sa.Text(), nullable=True))
    op.add_column("questions", sa.Column("key_point_text", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("questions", "key_point_text")
    op.drop_column("questions", "analysis_text")
    op.drop_column("question_candidates", "key_point_text")
    op.drop_column("question_candidates", "analysis_text")
