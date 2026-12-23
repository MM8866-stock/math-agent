"""新增英语正式题固定搭配逐次出现明细表。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0086_english_collocations"
down_revision = "0085_english_token_occurrences"
branch_labels = None
depends_on = None

_SEGMENT_ROLES_SQL = (
    "('passage', 'item_stem', 'option', 'word_bank', 'given_word', 'unclassified')"
)
_CATEGORIES_SQL = (
    "('phrasal_verb', 'verb_prep', 'verb_nonfinite', 'adj_prep', "
    "'verb_noun', 'linking', 'prep_phrase', 'other')"
)


def upgrade() -> None:
    op.create_table(
        "english_collocation_occurrences",
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("collocation_key", sa.Text(), nullable=False),
        sa.Column("display", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=32), nullable=False),
        sa.Column("sources", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("sentence_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("matched_text", sa.Text(), nullable=False),
        sa.Column("segment_role", sa.String(length=32), nullable=False),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_english_collocation_occurrences_question",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["question_id", "sentence_index"],
            [
                "english_question_sentences.question_id",
                "english_question_sentences.sentence_index",
            ],
            name="fk_english_collocation_occurrences_sentence",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "question_id",
            "sentence_index",
            "char_start",
            "char_end",
            "collocation_key",
            name="pk_english_collocation_occurrences",
        ),
        sa.CheckConstraint(
            "sentence_index >= 0",
            name="ck_english_collocation_occurrences_sentence_nonneg",
        ),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start",
            name="ck_english_collocation_occurrences_char_span",
        ),
        sa.CheckConstraint(
            "length(collocation_key) > 0 AND length(display) > 0 AND length(matched_text) > 0",
            name="ck_english_collocation_occurrences_nonempty_texts",
        ),
        sa.CheckConstraint(
            f"category IN {_CATEGORIES_SQL}",
            name="ck_english_collocation_occurrences_category",
        ),
        sa.CheckConstraint(
            "cardinality(sources) > 0",
            name="ck_english_collocation_occurrences_sources_nonempty",
        ),
        sa.CheckConstraint(
            f"segment_role IN {_SEGMENT_ROLES_SQL}",
            name="ck_english_collocation_occurrences_segment_role",
        ),
    )
    op.create_index(
        "idx_english_collocation_occurrences_key",
        "english_collocation_occurrences",
        ["collocation_key"],
    )
    op.create_index(
        "idx_english_collocation_occurrences_category",
        "english_collocation_occurrences",
        ["category", "collocation_key"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_english_collocation_occurrences_category",
        table_name="english_collocation_occurrences",
    )
    op.drop_index(
        "idx_english_collocation_occurrences_key",
        table_name="english_collocation_occurrences",
    )
    op.drop_table("english_collocation_occurrences")
