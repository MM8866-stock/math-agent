"""英语正式题句子、逐次分词与词形还原派生数据模型。"""

from __future__ import annotations

from datetime import datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

ENGLISH_SEGMENT_ROLES: tuple[str, ...] = (
    "passage",
    "item_stem",
    "option",
    "word_bank",
    "given_word",
    "unclassified",
)
_SEGMENT_ROLES_SQL = (
    "('passage', 'item_stem', 'option', 'word_bank', 'given_word', 'unclassified')"
)


class EnglishQuestionSentence(Base):
    """单道英语正式题清洗后的英文句子明细（供真题例句展示与偏移定位）。"""

    __tablename__ = "english_question_sentences"
    __table_args__ = (
        PrimaryKeyConstraint(
            "question_id",
            "sentence_index",
            name="pk_english_question_sentences",
        ),
        CheckConstraint(
            "sentence_index >= 0",
            name="ck_english_question_sentences_index_nonneg",
        ),
        CheckConstraint(
            f"segment_role IN {_SEGMENT_ROLES_SQL}",
            name="ck_english_question_sentences_segment_role",
        ),
        CheckConstraint(
            "length(text) > 0",
            name="ck_english_question_sentences_text_nonempty",
        ),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "questions.id",
            name="fk_english_question_sentences_question",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    sentence_index: Mapped[int] = mapped_column(Integer, nullable=False)
    segment_role: Mapped[str] = mapped_column(String(32), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)


class EnglishWordOccurrence(Base):
    """单道英语正式题的实词逐次出现明细。"""

    __tablename__ = "english_word_occurrences"
    __table_args__ = (
        PrimaryKeyConstraint(
            "question_id",
            "sentence_index",
            "char_start",
            name="pk_english_word_occurrences",
        ),
        ForeignKeyConstraint(
            ["question_id", "sentence_index"],
            [
                "english_question_sentences.question_id",
                "english_question_sentences.sentence_index",
            ],
            name="fk_english_word_occurrences_sentence",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "sentence_index >= 0",
            name="ck_english_word_occurrences_sentence_nonneg",
        ),
        CheckConstraint(
            "char_start >= 0 AND char_end > char_start",
            name="ck_english_word_occurrences_char_span",
        ),
        CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_word_occurrences_lemma_lowercase",
        ),
        CheckConstraint(
            "length(surface) > 0 AND surface = lower(surface)",
            name="ck_english_word_occurrences_surface_lowercase",
        ),
        CheckConstraint(
            "pos IN ('NOUN', 'VERB', 'ADJ', 'ADV')",
            name="ck_english_word_occurrences_pos",
        ),
        CheckConstraint(
            f"segment_role IN {_SEGMENT_ROLES_SQL}",
            name="ck_english_word_occurrences_segment_role",
        ),
        CheckConstraint(
            "(glossed AND gloss_text IS NOT NULL AND length(gloss_text) > 0) "
            "OR (NOT glossed AND gloss_text IS NULL)",
            name="ck_english_word_occurrences_gloss_consistency",
        ),
        Index("idx_english_word_occurrences_lemma", "lemma"),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "questions.id",
            name="fk_english_word_occurrences_question",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    sentence_index: Mapped[int] = mapped_column(Integer, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    lemma: Mapped[str] = mapped_column(Text, nullable=False)
    pos: Mapped[str] = mapped_column(String(16), nullable=False)
    surface: Mapped[str] = mapped_column(Text, nullable=False)
    segment_role: Mapped[str] = mapped_column(String(32), nullable=False)
    glossed: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=text("false"),
    )
    gloss_text: Mapped[str | None] = mapped_column(Text, nullable=True)


class EnglishQuestionVocabularyState(Base):
    """每道英语正式题的分词与词形还原分析状态。"""

    __tablename__ = "english_question_vocabulary_states"
    __table_args__ = (
        PrimaryKeyConstraint(
            "question_id",
            name="pk_english_question_vocabulary_states",
        ),
        CheckConstraint(
            "length(text_hash) = 64",
            name="ck_english_question_vocabulary_states_hash_len",
        ),
        CheckConstraint(
            "analyzer_version > 0",
            name="ck_english_question_vocabulary_states_version_pos",
        ),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "questions.id",
            name="fk_english_question_vocabulary_states_question",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    text_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    analyzer_version: Mapped[int] = mapped_column(Integer, nullable=False)
    analyzed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
