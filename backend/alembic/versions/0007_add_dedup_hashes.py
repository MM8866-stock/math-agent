"""add deduplication hashes

Revision ID: 0007_add_dedup_hashes
Revises: 0006_add_trgm_search_indexes
Create Date: 2026-06-17
"""

from alembic import op
import sqlalchemy as sa


revision = "0007_add_dedup_hashes"
down_revision = "0006_trgm_search"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 files、question_drafts、questions 增加去重哈希列并建立索引。"""
    op.add_column("files", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("question_drafts", sa.Column("stem_hash", sa.String(length=64), nullable=True))
    op.add_column("question_drafts", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.add_column("questions", sa.Column("stem_hash", sa.String(length=64), nullable=True))
    op.add_column("questions", sa.Column("content_hash", sa.String(length=64), nullable=True))
    op.create_index("idx_files_content_hash", "files", ["tenant_id", "content_hash"])
    op.create_index("idx_drafts_hashes", "question_drafts", ["tenant_id", "stem_hash", "content_hash"])
    op.create_index("idx_questions_hashes", "questions", ["tenant_id", "stem_hash", "content_hash"])


def downgrade() -> None:
    """删除上述三个哈希索引与对应的哈希列。"""
    op.drop_index("idx_questions_hashes", table_name="questions")
    op.drop_index("idx_drafts_hashes", table_name="question_drafts")
    op.drop_index("idx_files_content_hash", table_name="files")
    op.drop_column("questions", "content_hash")
    op.drop_column("questions", "stem_hash")
    op.drop_column("question_drafts", "content_hash")
    op.drop_column("question_drafts", "stem_hash")
    op.drop_column("files", "content_hash")
