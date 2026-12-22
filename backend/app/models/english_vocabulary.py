"""英语正式题分词与词形还原派生数据模型。"""

from __future__ import annotations

from datetime import datetime
import uuid

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    PrimaryKeyConstraint,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class EnglishWordOccurrence(Base):
    """单道英语正式题的实词词形还原统计明细。"""

    __tablename__ = "english_word_occurrences"
    __table_args__ = (
        PrimaryKeyConstraint(
            "question_id",
            "lemma",
            "pos",
            name="pk_english_word_occurrences",
        ),
        CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_word_occurrences_lemma_lowercase",
        ),
        CheckConstraint(
            "pos IN ('NOUN', 'VERB', 'ADJ', 'ADV')",
            name="ck_english_word_occurrences_pos",
        ),
        CheckConstraint(
            "count > 0",
            name="ck_english_word_occurrences_count_positive",
        ),
        CheckConstraint(
            "cardinality(surface_forms) > 0",
            name="ck_english_word_occurrences_surface_forms_nonempty",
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
    lemma: Mapped[str] = mapped_column(Text, nullable=False)
    pos: Mapped[str] = mapped_column(String(16), nullable=False)
    count: Mapped[int] = mapped_column(Integer, nullable=False)
    surface_forms: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)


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
