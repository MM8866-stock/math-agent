"""Add school column and index to papers."""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0069_add_paper_school"
down_revision = "0068_solution_generation_role"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("school", sa.String(length=128), nullable=True))
    op.create_index("idx_papers_school", "papers", ["school"], unique=False)


def downgrade() -> None:
    op.drop_index("idx_papers_school", table_name="papers")
    op.drop_column("papers", "school")
