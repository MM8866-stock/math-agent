"""Index a lossy search bucket only. Full identity is checked at publication."""

from alembic import op

revision = "0074_import_identity"
down_revision = "0073_question_merge"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Only a lookup accelerator. Changed stems are reindexed by PostgreSQL itself.
    op.execute("""CREATE INDEX idx_questions_import_bucket ON questions
        (md5(regexp_replace(stem_text COLLATE "C", '[^0-9一-鿿]', '', 'g')))
        WHERE merged_into_id IS NULL""")


def downgrade() -> None:
    op.drop_index("idx_questions_import_bucket", table_name="questions")
