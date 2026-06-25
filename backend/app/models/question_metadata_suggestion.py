"""Metadata suggestions for draft/question topic and difficulty enrichment."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, Float, ForeignKey, Index, Integer, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class MetadataSuggestionStatus(str, enum.Enum):
    """元数据建议处理状态。

    用途:
        区分当前有效建议、已采纳建议、已拒绝建议和被新建议替代的历史建议。
    """

    # 建议只允许一个业务结论：待处理、采纳、拒绝或被新建议替代。
    active = "active"
    accepted = "accepted"
    rejected = "rejected"
    superseded = "superseded"


class QuestionMetadataSuggestion(Base):
    """知识点和难度的自动分类建议。

    字段说明:
        draft_id/question_id: 建议归属，可以指向草稿或正式题。
        primary_topic_id/knowledge_points/difficulty_*: 建议的元数据内容。
        confidence/evidence/raw_output: 置信度、证据和模型原始输出。
    """

    # 自动分类结果先作为建议落库，人工确认后再写回 draft/question 的元数据字段。
    __tablename__ = "question_metadata_suggestions"
    __table_args__ = (
        Index("idx_metadata_suggestions_draft_status", "draft_id", "status"),
        Index("idx_metadata_suggestions_question_status", "question_id", "status"),
        Index("idx_metadata_suggestions_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    draft_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("question_drafts.id", ondelete="CASCADE")
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("questions.id", ondelete="CASCADE")
    )

    source: Mapped[str] = mapped_column(String(32), nullable=False, default="llm")
    model: Mapped[str | None] = mapped_column(String(128))
    prompt_version: Mapped[str | None] = mapped_column(String(64))

    primary_topic_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("topics.id")
    )
    knowledge_points: Mapped[dict | None] = mapped_column(JSONB)
    difficulty: Mapped[int | None] = mapped_column(Integer)
    difficulty_score: Mapped[int | None] = mapped_column(Integer)
    difficulty_label: Mapped[str | None] = mapped_column(String(64))
    difficulty_meta: Mapped[dict | None] = mapped_column(JSONB)
    difficulty_rubric_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("difficulty_rubrics.id")
    )

    confidence: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[dict | None] = mapped_column(JSONB)
    raw_output: Mapped[dict | None] = mapped_column(JSONB)
    error_message: Mapped[str | None] = mapped_column(Text)
    status: Mapped[MetadataSuggestionStatus] = mapped_column(
        Enum(MetadataSuggestionStatus, name="metadata_suggestion_status_enum"),
        nullable=False,
        default=MetadataSuggestionStatus.active,
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
