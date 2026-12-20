"""Update import bucket expression index to ignore TeX blank spacing lengths."""

from alembic import op

revision = "0080_import_identity_bucket"
down_revision = "0079_grading_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("idx_questions_import_bucket", table_name="questions", if_exists=True)
    op.execute(
        r"""CREATE INDEX idx_questions_import_bucket ON questions (
            md5(regexp_replace(
                regexp_replace(
                    stem_text COLLATE "C",
                    '\\(hspace\*?\s*\{[^{}]*\}|kern\s*[-+]?[0-9.]+\s*[a-zA-Z]{2})',
                    '',
                    'g'
                ),
                '[^0-9一-鿿]',
                '',
                'g'
            ))
        ) WHERE merged_into_id IS NULL"""
    )


def downgrade() -> None:
    op.drop_index("idx_questions_import_bucket", table_name="questions", if_exists=True)
    op.execute(
        """CREATE INDEX idx_questions_import_bucket ON questions
        (md5(regexp_replace(stem_text COLLATE "C", '[^0-9一-鿿]', '', 'g')))
        WHERE merged_into_id IS NULL"""
    )
