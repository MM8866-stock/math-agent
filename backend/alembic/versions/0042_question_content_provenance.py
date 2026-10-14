"""Store answer and solution provenance without backfilling existing questions.

Revision ID: 0042_question_content_provenance
Revises: 0041_figure_option_label
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0042_question_content_provenance"
down_revision = "0041_figure_option_label"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """增加可空来源列，旧题保持 NULL，不加载业务模块或写入默认来源。"""
    op.add_column(
        "questions",
        sa.Column("content_provenance", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    """仅移除本迁移新增的来源列。"""
    op.drop_column("questions", "content_provenance")
