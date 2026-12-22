"""为在库主记录增加数学等价和中文同义候选的检索索引。"""

from alembic import op

revision = "0082_import_semantic_bucket"
down_revision = "0081_english_written_kind"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 与 import_identity._SEMANTIC_BUCKET_SQL_EXPR 相同。只增加派生索引，保留严格检索索引。
    op.execute("""
        CREATE INDEX idx_questions_import_semantic_bucket ON questions
        (md5(split_part(translate(regexp_replace(stem_text COLLATE "C",
            '[^一-鿿]', '', 'g'), '已知若试的值', ''), '还', 1)))
        WHERE merged_into_id IS NULL
    """)


def downgrade() -> None:
    op.drop_index("idx_questions_import_semantic_bucket", table_name="questions")
