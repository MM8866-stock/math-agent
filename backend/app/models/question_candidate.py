"""Questions split from one import job before formalization."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.question import QuestionType
from app.utils.tracing import get_trace_id


class CandidateStatus(str, enum.Enum):
    """候选题状态枚举：处理中/待审核/重复/已通过/已拒绝/被取代。"""
    processing = "processing"
    review_required = "review_required"
    duplicate = "duplicate"
    approved = "approved"
    rejected = "rejected"
    superseded = "superseded"


class QuestionCandidate(Base):
    """导入任务拆出的候选题：按任务+source_order 唯一，保留拆分证据与置信度，version 做乐观锁。"""
    __tablename__ = "question_candidates"
    __table_args__ = (
        UniqueConstraint(
            "import_job_id",
            "source_order",
            name="uq_question_candidates_job_source_order",
        ),
        CheckConstraint(
            "source_order > 0", name="ck_question_candidates_source_order_positive"
        ),
        CheckConstraint(
            "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)",
            name="ck_question_candidates_confidence_range",
        ),
        Index("idx_question_candidates_status_created", "status", "created_at"),
        Index("idx_question_candidates_fingerprint", "content_fingerprint"),
        Index("idx_question_candidates_duplicate_target", "duplicate_of_question_id"),
        Index(
            "idx_question_candidates_embedding_stale",
            "id",
            postgresql_where=text("embedding_status = 'stale'"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    import_job_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("import_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_order: Mapped[int] = mapped_column(Integer, nullable=False)
    question_no: Mapped[str | None] = mapped_column(String(64))
    page_range: Mapped[dict | None] = mapped_column(JSONB)
    markdown_span: Mapped[dict | None] = mapped_column(JSONB)
    block_ids: Mapped[dict | None] = mapped_column(JSONB)
    split_evidence: Mapped[dict | None] = mapped_column(JSONB)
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
    formulas: Mapped[dict | None] = mapped_column(JSONB)
    figures: Mapped[dict | None] = mapped_column(JSONB)
    content_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    mineru_metrics: Mapped[dict | None] = mapped_column(JSONB)
    splitting_metrics: Mapped[dict | None] = mapped_column(JSONB)
    completeness_metrics: Mapped[dict | None] = mapped_column(JSONB)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    hard_gate_failed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    embedding_status: Mapped[str | None] = mapped_column(String(32))
    embedding_trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    status: Mapped[CandidateStatus] = mapped_column(
        PGEnum(
            CandidateStatus,
            name="question_candidate_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default="processing",
    )
    duplicate_of_question_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("questions.id", ondelete="RESTRICT")
    )
    duplicate_similarity: Mapped[Decimal | None] = mapped_column(Numeric(6, 5))
    duplicate_evidence: Mapped[dict | None] = mapped_column(JSONB)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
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
