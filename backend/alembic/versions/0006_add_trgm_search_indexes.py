"""add pg_trgm indexes for ILIKE question search

The 'simple' tsvector config does not segment Chinese text, so keyword search
effectively relies on the ILIKE fallback. Trigram GIN indexes keep that
fallback from scanning the whole questions table.

Requires the pg_trgm extension; CREATE EXTENSION needs sufficient privileges
(superuser or a role granted CREATE on the database). If this migration fails
with a permission error, run `CREATE EXTENSION pg_trgm;` as a superuser once,
then rerun `alembic upgrade head`.

Revision ID: 0006_trgm_search
Revises: 0005_ingestion_issues
Create Date: 2026-06-12

"""
from typing import Sequence, Union

from alembic import op


revision: str = "0006_trgm_search"
down_revision: Union[str, None] = "0005_ingestion_issues"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """启用 pg_trgm 并为 questions 的题干、答案文本建立 GIN 三元组索引，支撑中文 ILIKE 检索。"""
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_questions_stem_trgm "
        "ON questions USING gin (stem_text gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_questions_answer_trgm "
        "ON questions USING gin (answer_text gin_trgm_ops)"
    )


def downgrade() -> None:
    """删除 questions 题干与答案的三元组索引。"""
    op.execute("DROP INDEX IF EXISTS idx_questions_answer_trgm")
    op.execute("DROP INDEX IF EXISTS idx_questions_stem_trgm")
