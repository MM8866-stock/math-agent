"""Update import bucket expression index to ignore TeX blank spacing lengths."""

from alembic import op

revision = "0080_import_identity_bucket"
down_revision = "0079_grading_receipts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("idx_questions_import_bucket", table_name="questions", if_exists=True)
    # 显式列出 ASCII 空白、NBSP(\u00a0) 与全角空格(\u3000)，确保 COLLATE "C" 与 Python _bucket 完全一致。
    op.execute(
        "CREATE INDEX idx_questions_import_bucket ON questions (\n"
        "    md5(regexp_replace(\n"
        "        regexp_replace(\n"
        '            stem_text COLLATE "C",\n'
        "            '\\\\(hspace\\*?[ \\t\\n\\r\\f\\v\u00a0\u3000]*\\{[^{}]*\\}|kern[ \\t\\n\\r\\f\\v\u00a0\u3000]*[-+]?[0-9.]+[ \\t\\n\\r\\f\\v\u00a0\u3000]*[a-zA-Z]{2})',\n"
        "            '',\n"
        "            'g'\n"
        "        ),\n"
        "        '[^0-9一-鿿]',\n"
        "        '',\n"
        "        'g'\n"
        "    ))\n"
        ") WHERE merged_into_id IS NULL"
    )


def downgrade() -> None:
    op.drop_index("idx_questions_import_bucket", table_name="questions", if_exists=True)
    op.execute(
        """CREATE INDEX idx_questions_import_bucket ON questions
        (md5(regexp_replace(stem_text COLLATE "C", '[^0-9一-鿿]', '', 'g')))
        WHERE merged_into_id IS NULL"""
    )
