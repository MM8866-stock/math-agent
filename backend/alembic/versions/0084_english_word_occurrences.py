"""新增英语正式题分词与词形还原统计表及分析状态表。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0084_english_word_occurrences"
down_revision = "0083_reviewed_figure_pair_proofs"
branch_labels = None
depends_on = None


def upgrade() -> None:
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

    op.create_table(
        "english_question_vocabulary_states",
        sa.Column("question_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("text_hash", sa.String(length=64), nullable=False),
        sa.Column("analyzer_version", sa.Integer(), nullable=False),
        sa.Column(
            "analyzed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["question_id"],
            ["questions.id"],
            name="fk_english_question_vocabulary_states_question",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "question_id",
            name="pk_english_question_vocabulary_states",
        ),
        sa.CheckConstraint(
            "length(text_hash) = 64",
            name="ck_english_question_vocabulary_states_hash_len",
        ),
        sa.CheckConstraint(
            "analyzer_version > 0",
            name="ck_english_question_vocabulary_states_version_pos",
        ),
    )


def downgrade() -> None:
    op.drop_table("english_question_vocabulary_states")
    op.drop_index(
        "idx_english_word_occurrences_lemma",
        table_name="english_word_occurrences",
    )
    op.drop_table("english_word_occurrences")
