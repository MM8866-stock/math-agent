"""Canonical shared questions."""

import enum
import uuid
from datetime import datetime
from typing import Literal, get_args

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    desc,
    func,
    event,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID as PG_UUID
from sqlalchemy.orm import Mapped, Session, mapped_column, with_loader_criteria

from app.database import Base
from app.models.question_metadata import (
    APPLICABILITY_VALUES,
    REVIEW_STATUSES,
    in_values_clause,
)
from app.utils.tracing import get_trace_id


# 0080 和 0082 的表达式索引与导入去重查询共用同一表达式。
IMPORT_BUCKET_SQL = (
    'md5(regexp_replace('
    'regexp_replace(stem_text COLLATE "C", '
    "'\\\\(hspace\\*?[ \\t\\n\\r\\f\\v\u00a0\u3000]*\\{[^{}]*\\}"
    "|kern[ \\t\\n\\r\\f\\v\u00a0\u3000]*[-+]?[0-9.]+[ \\t\\n\\r\\f\\v\u00a0\u3000]*[a-zA-Z]{2})', '', 'g'), "
    "'[^0-9一-鿿]', '', 'g'))"
)
IMPORT_SEMANTIC_BUCKET_SQL = (
    'md5(split_part(translate(regexp_replace(stem_text COLLATE "C", '
    "'[^一-鿿]', '', 'g'), '已知若试的值', ''), '还', 1))"
)

EnglishWrittenKind = Literal[
    "grammar_fill", "vocabulary_bank", "cloze", "reading_comprehension",
    "sentence_restoration", "summary_writing", "translation", "guided_writing",
    # 高一、高二同步卷及历史卷还包含这些笔试题型。
    "single_choice", "blank_filling", "other_subjective",
]
ENGLISH_WRITTEN_KINDS = get_args(EnglishWrittenKind)


class QuestionType(str, enum.Enum):
    """题型枚举：选择/填空/解答/证明/未知。"""
    choice = "choice"
    fill_blank = "fill_blank"
    subjective = "subjective"
    proof = "proof"
    unknown = "unknown"


class QuestionQuality(str, enum.Enum):
    """题目质量状态枚举：active 正式、provisional 暂定。"""
    active = "active"
    provisional = "provisional"


class Question(Base):
    """共享正式题目：自增题号唯一，题干与答案带全文/三元组索引，version 做乐观锁。"""
    __tablename__ = "questions"
    __table_args__ = (
        Index("idx_questions_content_fingerprint", "content_fingerprint"),
        Index("idx_questions_merged_into", "merged_into_id"),
        Index(
            "idx_questions_provisional",
            "id",
            postgresql_where=text("quality_status = 'provisional'"),
        ),
        Index(
            "idx_questions_active_created",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index(
            "idx_questions_active_subject_type_created",
            "subject",
            "question_type",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index(
            "idx_questions_active_text_flags",
            "has_answer_text",
            "has_solution_text",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index(
            "idx_questions_active_knowledge_state",
            "knowledge_applicability",
            "knowledge_review_status",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index(
            "idx_questions_active_difficulty_state",
            "difficulty_applicability",
            "difficulty_review_status",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index(
            "idx_questions_options_trgm",
            "options_search_text",
            postgresql_using="gin",
            postgresql_ops={"options_search_text": "gin_trgm_ops"},
            postgresql_where=text("options_search_text IS NOT NULL"),
        ),
        CheckConstraint("merged_into_id <> id", name="ck_questions_no_self_merge"),
        CheckConstraint(
            "english_question_kind IS NULL OR (subject = 'english' AND "
            + in_values_clause("english_question_kind", ENGLISH_WRITTEN_KINDS) + ")",
            name="ck_questions_english_written_kind",
        ),
        Index(
            "idx_questions_type_subject_grade", "question_type", "subject", "grade"
        ),
        Index("idx_questions_import_bucket", text(IMPORT_BUCKET_SQL), postgresql_where=text("merged_into_id IS NULL")),
        Index(
            "idx_questions_import_semantic_bucket", text(IMPORT_SEMANTIC_BUCKET_SQL),
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index(
            "idx_questions_cjk_bigrams",
            # 保留 PostgreSQL 反射的左结合括号，避免 Alembic 重建等价索引。
            text(
                "cjk_bigrams((((COALESCE(stem_text, '') || chr(31)) "
                "|| COALESCE(answer_text, '')) || chr(31)) || COALESCE(options_search_text, ''))"
            ),
            postgresql_using="gin",
            postgresql_where=text("merged_into_id IS NULL"),
        ),
        Index("idx_questions_stem_tsv", "stem_tsv", postgresql_using="gin"),
        Index(
            "idx_questions_stem_trgm",
            "stem_text",
            postgresql_using="gin",
            postgresql_ops={"stem_text": "gin_trgm_ops"},
        ),
        Index(
            "idx_questions_answer_trgm",
            "answer_text",
            postgresql_using="gin",
            postgresql_ops={"answer_text": "gin_trgm_ops"},
        ),
        CheckConstraint(
            "knowledge_review_status IS NULL OR "
            + in_values_clause("knowledge_review_status", REVIEW_STATUSES),
            name="ck_questions_knowledge_review_status",
        ),
        CheckConstraint(
            "knowledge_applicability IS NULL OR "
            + in_values_clause("knowledge_applicability", APPLICABILITY_VALUES),
            name="ck_questions_knowledge_applicability",
        ),
        CheckConstraint(
            "difficulty_review_status IS NULL OR "
            + in_values_clause("difficulty_review_status", REVIEW_STATUSES),
            name="ck_questions_difficulty_review_status",
        ),
        CheckConstraint(
            "difficulty_applicability IS NULL OR "
            + in_values_clause("difficulty_applicability", APPLICABILITY_VALUES),
            name="ck_questions_difficulty_applicability",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id", name="fk_questions_merged_into", ondelete="RESTRICT"),
    )
    question_number: Mapped[int] = mapped_column(
        BigInteger, Identity(), nullable=False, unique=True
    )
    question_type: Mapped[QuestionType] = mapped_column(
        PGEnum(QuestionType, name="question_type_enum", create_type=False),
        nullable=False,
    )
    stem_text: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[dict | None] = mapped_column(JSONB)
    answer_text: Mapped[str | None] = mapped_column(Text)
    analysis_text: Mapped[str | None] = mapped_column(Text)
    solution_text: Mapped[str | None] = mapped_column(Text)
    key_point_text: Mapped[str | None] = mapped_column(Text)
    notes_text: Mapped[str | None] = mapped_column(Text)
    content_provenance: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    formulas: Mapped[dict | None] = mapped_column(JSONB)
    figures: Mapped[dict | None] = mapped_column(JSONB)
    embedding_trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    content_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(
        String(64), nullable=False, server_default="math"
    )
    english_question_kind: Mapped[str | None] = mapped_column(String(40))
    stage: Mapped[str | None] = mapped_column(String(64))
    grade: Mapped[str | None] = mapped_column(String(64))
    knowledge_points: Mapped[dict | None] = mapped_column(JSONB)
    difficulty_score: Mapped[int | None] = mapped_column(Integer)
    difficulty_label: Mapped[str | None] = mapped_column(String(64))
    difficulty_rubric_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("difficulty_rubrics.id", ondelete="RESTRICT"),
    )
    current_knowledge_assessment_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "question_metadata_assessments.id",
            ondelete="SET NULL",
            name="fk_questions_current_knowledge_assessment",
            use_alter=True,
        ),
    )
    current_difficulty_assessment_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "question_metadata_assessments.id",
            ondelete="SET NULL",
            name="fk_questions_current_difficulty_assessment",
            use_alter=True,
        ),
    )
    knowledge_review_status: Mapped[str | None] = mapped_column(String(16))
    knowledge_applicability: Mapped[str | None] = mapped_column(String(16))
    difficulty_review_status: Mapped[str | None] = mapped_column(String(16))
    difficulty_applicability: Mapped[str | None] = mapped_column(String(16))
    quality_status: Mapped[QuestionQuality] = mapped_column(
        PGEnum(
            QuestionQuality,
            name="question_quality_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default="active",
    )
    created_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="SET NULL")
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    stem_tsv: Mapped[str | None] = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', coalesce(stem_text, ''))", persisted=True
        ),
    )
    has_answer_text: Mapped[bool] = mapped_column(
        Boolean,
        Computed(
            r"COALESCE(length(btrim(answer_text, E'\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000')), 0) > 0",
            persisted=True,
        ),
        nullable=False,
    )
    has_solution_text: Mapped[bool] = mapped_column(
        Boolean,
        Computed(
            r"COALESCE(length(btrim(solution_text, E'\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \u0085\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000')), 0) > 0",
            persisted=True,
        ),
        nullable=False,
    )
    options_search_text: Mapped[str | None] = mapped_column(
        Text,
        Computed("question_options_search_text(options_json)", persisted=True),
        nullable=True,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    @classmethod
    def has_merged_sources(cls, question_id: uuid.UUID):
        """删除主记录前检查归档引用，避免丢失历史题目的指向。"""
        return select(cls.id).where(cls.merged_into_id == question_id).limit(1).execution_options(
            include_merged_questions=True,
        )


@event.listens_for(Session, "do_orm_execute")
def _exclude_merged_questions(execution) -> None:
    """同步与异步会话共用有效题范围。仅历史核对和归并维护显式读取归档。"""
    if (
        execution.is_orm_statement
        and (execution.is_select or execution.is_update or execution.is_delete)
        and not execution.execution_options.get("include_merged_questions", False)
    ):
        execution.statement = execution.statement.options(
            with_loader_criteria(Question, Question.merged_into_id.is_(None), include_aliases=True)
        )
