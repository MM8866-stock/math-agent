"""restore pg_trgm indexes lost in the 0018 questions rebuild

0006 added trigram GIN indexes because the 'simple' tsvector config cannot
segment Chinese text, so keyword search relies on the ILIKE fallback. The
0018 shared-bank migration dropped and recreated the questions table but only
restored the fingerprint / (type, subject, grade) / stem_tsv indexes, leaving
ILIKE search on sequential scans. Recreate the trigram indexes for stem_text
and answer_text.

Requires the pg_trgm extension; CREATE EXTENSION needs sufficient privileges
(superuser or a role granted CREATE on the database). If this migration fails
with a permission error, run `CREATE EXTENSION pg_trgm;` as a superuser once,
then rerun `alembic upgrade head`.

Revision ID: 0023_question_trgm
Revises: 0022_embedding_namespace_compat
Create Date: 2026-07-26

"""
from typing import Sequence, Union

from alembic import op


revision: str = "0023_question_trgm"
down_revision: Union[str, None] = "0022_embedding_namespace_compat"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """重建 0018 重建 questions 表时丢失的 pg_trgm 题干/答案三元组索引。"""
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
    """删除这两个重建的三元组索引。"""
    op.execute("DROP INDEX IF EXISTS idx_questions_answer_trgm")
    op.execute("DROP INDEX IF EXISTS idx_questions_stem_trgm")
