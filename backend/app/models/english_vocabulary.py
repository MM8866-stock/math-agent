"""英语正式题句子、逐次分词还原与固定搭配派生数据模型。"""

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
from sqlalchemy.dialects.postgresql import ARRAY, UUID as PG_UUID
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
ENGLISH_COLLOCATION_CATEGORIES: tuple[str, ...] = (
    "phrasal_verb",
    "verb_prep",
    "verb_nonfinite",
    "adj_prep",
    "verb_noun",
    "linking",
    "prep_phrase",
    "noun_prep",
    "verb_adj",
    "quantity_time",
    "comparison",
    "other",
)
ENGLISH_CURRICULUM_LEVELS: tuple[str, ...] = (
    "primary",
    "junior",
    "senior_required",
    "senior_elective",
    "unlisted",
)
_SEGMENT_ROLES_SQL = (
    "('passage', 'item_stem', 'option', 'word_bank', 'given_word', 'unclassified')"
)
_CATEGORIES_SQL = str(ENGLISH_COLLOCATION_CATEGORIES)
_CURRICULUM_LEVELS_SQL = str(ENGLISH_CURRICULUM_LEVELS)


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
        Index("idx_english_word_lemma_prefix", "lemma", postgresql_ops={"lemma": "text_pattern_ops"}),
        Index("idx_english_word_surface_prefix", "surface", postgresql_ops={"surface": "text_pattern_ops"}),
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


class EnglishCollocationOccurrence(Base):
    """单道英语正式题的固定搭配与非谓语句型逐次出现明细。"""

    __tablename__ = "english_collocation_occurrences"
    __table_args__ = (
        PrimaryKeyConstraint(
            "question_id",
            "sentence_index",
            "char_start",
            "char_end",
            "collocation_key",
            name="pk_english_collocation_occurrences",
        ),
        ForeignKeyConstraint(
            ["question_id", "sentence_index"],
            [
                "english_question_sentences.question_id",
                "english_question_sentences.sentence_index",
            ],
            name="fk_english_collocation_occurrences_sentence",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "sentence_index >= 0",
            name="ck_english_collocation_occurrences_sentence_nonneg",
        ),
        CheckConstraint(
            "char_start >= 0 AND char_end > char_start",
            name="ck_english_collocation_occurrences_char_span",
        ),
        CheckConstraint(
            "length(collocation_key) > 0 AND length(display) > 0 AND length(matched_text) > 0",
            name="ck_english_collocation_occurrences_nonempty_texts",
        ),
        CheckConstraint(
            f"category IN {_CATEGORIES_SQL}",
            name="ck_english_collocation_occurrences_category",
        ),
        CheckConstraint(
            "cardinality(sources) > 0",
            name="ck_english_collocation_occurrences_sources_nonempty",
        ),
        CheckConstraint(
            f"segment_role IN {_SEGMENT_ROLES_SQL}",
            name="ck_english_collocation_occurrences_segment_role",
        ),
        Index("idx_english_collocation_occurrences_key", "collocation_key"),
        Index(
            "idx_english_collocation_occurrences_category",
            "category",
            "collocation_key",
        ),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "questions.id",
            name="fk_english_collocation_occurrences_question",
            ondelete="CASCADE",
        ),
        nullable=False,
    )
    collocation_key: Mapped[str] = mapped_column(Text, nullable=False)
    display: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    sources: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    sentence_index: Mapped[int] = mapped_column(Integer, nullable=False)
    char_start: Mapped[int] = mapped_column(Integer, nullable=False)
    char_end: Mapped[int] = mapped_column(Integer, nullable=False)
    matched_text: Mapped[str] = mapped_column(Text, nullable=False)
    segment_role: Mapped[str] = mapped_column(String(32), nullable=False)


class EnglishQuestionVocabularyState(Base):
    """每道英语正式题的分词与固定搭配分析状态。"""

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


class EnglishCollocationGrade(Base):
    """按词典键缓存当前提示词版本的分级；人工改判永久优先于模型。"""

    __tablename__ = "english_collocation_grades"
    __table_args__ = (
        CheckConstraint("verdict IN ('gaokao', 'rare')", name="ck_english_grade_verdict"),
        CheckConstraint("source IN ('model', 'manual')", name="ck_english_grade_source"),
    )
    collocation_key: Mapped[str] = mapped_column(Text, primary_key=True)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    model: Mapped[str] = mapped_column(Text, nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="model", server_default="model")
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    graded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class EnglishFamilyCount(Base):
    """每题每词族一行，词性只用于整族筛选。"""

    __tablename__ = "english_family_counts"
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True
    )
    headword: Mapped[str] = mapped_column(Text(collation="C"), primary_key=True)
    total: Mapped[int]
    tested: Mapped[int]
    members: Mapped[list[str]] = mapped_column(ARRAY(Text))
    tested_members: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    positions: Mapped[list[str]] = mapped_column(ARRAY(Text))
    tested_positions: Mapped[list[str] | None] = mapped_column(ARRAY(Text))


class EnglishCollocationCount(Base):
    """保留每次命中的规范写法，以便筛选后精确计算众数。"""

    __tablename__ = "english_collocation_counts"
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True
    )
    collocation_key: Mapped[str] = mapped_column(Text, primary_key=True)
    category: Mapped[str] = mapped_column(Text, primary_key=True)
    displays: Mapped[list[str]] = mapped_column(ARRAY(Text))
    tested_displays: Mapped[list[str] | None] = mapped_column(ARRAY(Text))


class EnglishRankSnapshot(Base):
    """全范围加速层。scope 行存精确的题卷关系，缺失或不符时走逐题表。"""

    __tablename__ = "english_rank_snapshot"
    kind: Mapped[str] = mapped_column(Text, primary_key=True)
    term: Mapped[str] = mapped_column(Text, primary_key=True)
    category: Mapped[str] = mapped_column(Text, primary_key=True)
    detail: Mapped[str] = mapped_column(Text)
    paper_count: Mapped[int]
    question_count: Mapped[int]
    total_count: Mapped[int]
    tested_count: Mapped[int]


class EnglishCurriculumOverride(Base):
    """单词或词头的人工课标等级覆写；永久优先于离线课标词表。"""

    __tablename__ = "english_curriculum_overrides"
    __table_args__ = (
        CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_curriculum_overrides_lemma_lower",
        ),
        CheckConstraint(
            f"curriculum_level IN {_CURRICULUM_LEVELS_SQL}",
            name="ck_english_curriculum_overrides_level",
        ),
    )
    lemma: Mapped[str] = mapped_column(Text, primary_key=True)
    curriculum_level: Mapped[str] = mapped_column(String(32), nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class EnglishFamilyOverride(Base):
    """词族归属人工覆写；headword == lemma 表示强制拆分为独立词族。"""

    __tablename__ = "english_family_overrides"
    __table_args__ = (
        CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_family_overrides_lemma_lower",
        ),
        CheckConstraint(
            "length(headword) > 0 AND headword = lower(headword)",
            name="ck_english_family_overrides_headword_lower",
        ),
    )
    lemma: Mapped[str] = mapped_column(Text, primary_key=True)
    headword: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
