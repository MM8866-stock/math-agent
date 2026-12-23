"""英语词形反查与前缀建议索引。"""

from alembic import op

revision = "0094_english_lookup_indexes"
down_revision = "0093_learning_mistake_marks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for column in ("lemma", "surface"):
        op.create_index(
            f"idx_english_word_{column}_prefix", "english_word_occurrences", [column],
            postgresql_ops={column: "text_pattern_ops"},
        )


def downgrade() -> None:
    for column in ("lemma", "surface"):
        op.drop_index(f"idx_english_word_{column}_prefix", table_name="english_word_occurrences")
