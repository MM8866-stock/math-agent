"""将英语正式题分词统计升级为句子表与逐次出现明细表。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0085_english_token_occurrences"
down_revision = "0084_english_word_occurrences"
branch_labels = None
depends_on = None

_SEGMENT_ROLES_SQL = (
    "('passage', 'item_stem', 'option', 'word_bank', 'given_word', 'unclassified')"
)


def upgrade() -> None:
    # 旧汇总表为可由回填命令完整重建的派生数据，直接删表重建为逐次出现模型。
    op.drop_index(
        "idx_english_word_occurrences_lemma",
        table_name="english_word_occurrences",
    )
    op.drop_table("english_word_occurrences")

    op.create_table(
        "english_question_sentences",
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sentence_index", sa.Integer(), nullable=False),
        sa.Column("segment_role", sa.String(length=32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_english_question_sentences_question",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "question_id",
            "sentence_index",
            name="pk_english_question_sentences",
        ),
        sa.CheckConstraint(
            "sentence_index >= 0",
            name="ck_english_question_sentences_index_nonneg",
        ),
        sa.CheckConstraint(
            f"segment_role IN {_SEGMENT_ROLES_SQL}",
            name="ck_english_question_sentences_segment_role",
        ),
        sa.CheckConstraint(
            "length(text) > 0",
            name="ck_english_question_sentences_text_nonempty",
        ),
    )

    op.create_table(
        "english_word_occurrences",
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sentence_index", sa.Integer(), nullable=False),
        sa.Column("char_start", sa.Integer(), nullable=False),
        sa.Column("char_end", sa.Integer(), nullable=False),
        sa.Column("lemma", sa.Text(), nullable=False),
        sa.Column("pos", sa.String(length=16), nullable=False),
        sa.Column("surface", sa.Text(), nullable=False),
        sa.Column("segment_role", sa.String(length=32), nullable=False),
        sa.Column(
            "glossed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("gloss_text", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_english_word_occurrences_question",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["question_id", "sentence_index"],
            [
                "english_question_sentences.question_id",
                "english_question_sentences.sentence_index",
            ],
            name="fk_english_word_occurrences_sentence",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "question_id",
            "sentence_index",
            "char_start",
            name="pk_english_word_occurrences",
        ),
        sa.CheckConstraint(
            "sentence_index >= 0",
            name="ck_english_word_occurrences_sentence_nonneg",
        ),
        sa.CheckConstraint(
            "char_start >= 0 AND char_end > char_start",
            name="ck_english_word_occurrences_char_span",
        ),
        sa.CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_word_occurrences_lemma_lowercase",
        ),
        sa.CheckConstraint(
            "length(surface) > 0 AND surface = lower(surface)",
            name="ck_english_word_occurrences_surface_lowercase",
        ),
        sa.CheckConstraint(
            "pos IN ('NOUN', 'VERB', 'ADJ', 'ADV')",
            name="ck_english_word_occurrences_pos",
        ),
        sa.CheckConstraint(
            f"segment_role IN {_SEGMENT_ROLES_SQL}",
            name="ck_english_word_occurrences_segment_role",
        ),
        sa.CheckConstraint(
            "(glossed AND gloss_text IS NOT NULL AND length(gloss_text) > 0) "
            "OR (NOT glossed AND gloss_text IS NULL)",
            name="ck_english_word_occurrences_gloss_consistency",
        ),
    )
    op.create_index(
        "idx_english_word_occurrences_lemma",
        "english_word_occurrences",
        ["lemma"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_english_word_occurrences_lemma",
        table_name="english_word_occurrences",
    )
    op.drop_table("english_word_occurrences")
    op.drop_table("english_question_sentences")

    op.create_table(
        "english_word_occurrences",
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("lemma", sa.Text(), nullable=False),
        sa.Column("pos", sa.String(length=16), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("surface_forms", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_english_word_occurrences_question",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "question_id",
            "lemma",
            "pos",
            name="pk_english_word_occurrences",
        ),
        sa.CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_word_occurrences_lemma_lowercase",
        ),
        sa.CheckConstraint(
            "pos IN ('NOUN', 'VERB', 'ADJ', 'ADV')",
            name="ck_english_word_occurrences_pos",
        ),
        sa.CheckConstraint(
            "count > 0",
            name="ck_english_word_occurrences_count_positive",
        ),
        sa.CheckConstraint(
            "cardinality(surface_forms) > 0",
            name="ck_english_word_occurrences_surface_forms_nonempty",
        ),
    )
    op.create_index(
        "idx_english_word_occurrences_lemma",
        "english_word_occurrences",
        ["lemma"],
    )
