"""index stale question candidates for the embedding reconcile scan

reconcile_stale_embeddings runs every 60 seconds and drives its candidate
branch off `embedding_status = 'stale'`, a column with no index. In steady
state (no stale rows) that beat task still sequential-scans the whole
question_candidates table once a minute. A partial index keeps the scan
proportional to the number of stale rows, which is normally zero.

Revision ID: 0024_candidate_stale_idx
Revises: 0023_question_trgm
Create Date: 2026-07-26

"""
from typing import Sequence, Union

from alembic import op


revision: str = "0024_candidate_stale_idx"
down_revision: Union[str, None] = "0023_question_trgm"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """为 reconcile_stale_embeddings 的候选扫描建立 embedding_status='stale' 的部分索引。"""
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_question_candidates_embedding_stale "
        "ON question_candidates (id) WHERE embedding_status = 'stale'"
    )


def downgrade() -> None:
    """删除该 stale 候选部分索引。"""
    op.execute("DROP INDEX IF EXISTS idx_question_candidates_embedding_stale")
