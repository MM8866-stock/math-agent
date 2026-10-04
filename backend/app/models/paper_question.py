"""Ordered question occurrences within papers."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class PaperQuestion(Base):
    """试卷内题目的有序出现记录：source_order 从 1 起且卷内唯一，并保留来源证据与关联候选。"""
    __tablename__ = "paper_questions"
    __table_args__ = (
        UniqueConstraint(
            "paper_id",
            "source_order",
            name="uq_paper_questions_paper_source_order",
        ),
        CheckConstraint(
            "source_order > 0", name="ck_paper_questions_source_order_positive"
        ),
        Index("idx_paper_questions_question", "question_id"),
        Index("idx_paper_questions_candidate", "candidate_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    paper_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("papers.id", ondelete="CASCADE"),
        nullable=False,
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("question_candidates.id", ondelete="SET NULL")
    )
    source_order: Mapped[int] = mapped_column(Integer, nullable=False)
    question_no: Mapped[str | None] = mapped_column(String(64))
    page_range: Mapped[dict | None] = mapped_column(JSONB)
    markdown_span: Mapped[dict | None] = mapped_column(JSONB)
    block_ids: Mapped[dict | None] = mapped_column(JSONB)
    source_evidence: Mapped[dict | None] = mapped_column(JSONB)
    linked_by_job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
