"""正式题初加工：持久待办、历史产物及独立检索投影。"""

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import Boolean, Computed, DateTime, ForeignKey, Index, Integer, String, Text, desc, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionProcessingRun(Base):
    __tablename__ = "question_processing_runs"
    __table_args__ = (
        Index("ix_processing_dispatch", "status", "lease_expires_at"),
        Index("ix_processing_question_created", "question_id", "created_at"),
        Index(
            "ix_processing_published_latest",
            "question_id",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("is_published_run"),
        ),
        Index("uq_processing_active", "question_id", unique=True,
              postgresql_where=text("status IN ('queued', 'running')")),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("questions.id", ondelete="CASCADE"), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    trace_id: Mapped[str] = mapped_column(String(32), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    input_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    config_snapshot: Mapped[dict] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    generation: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict | None] = mapped_column(JSONB)
    requested_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    schema_version: Mapped[str | None] = mapped_column(
        Text,
        Computed("input_snapshot ->> 'schema_version'", persisted=True),
        nullable=True,
    )
    is_published_run: Mapped[bool] = mapped_column(
        Boolean,
        Computed("((config_snapshot ->> 'preview_version') IS NULL) OR (status = 'ready')", persisted=True),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class QuestionProcessingIdempotencyKey(Base):
    """每个已接受请求键固定指向一次执行，包括合并进活跃任务的请求。"""

    __tablename__ = "question_processing_idempotency_keys"

    idempotency_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("question_processing_runs.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class QuestionProcessingResult(Base):
    __tablename__ = "question_processing_results"
    __table_args__ = (
        Index(
            "ix_processing_cjk_bigrams", text("cjk_bigrams(search_text)"),
            postgresql_using="gin", postgresql_where=text("valid"),
        ),
        Index(
            "ix_processing_search_trgm",
            "search_text",
            postgresql_using="gin",
            postgresql_ops={"search_text": "gin_trgm_ops"},
            postgresql_where=text("valid"),
        ),
        Index("ix_processing_results_run_id", "run_id"),
        Index(
            "ix_processing_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_where=text("valid AND embedding IS NOT NULL"),
        ),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("questions.id", ondelete="CASCADE"), primary_key=True)
    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("question_processing_runs.id", ondelete="CASCADE"), nullable=False)
    input_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    valid: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    search_text: Mapped[str] = mapped_column(Text, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_space: Mapped[str | None] = mapped_column(String(256), index=True)
    embedding: Mapped[list[float] | None] = mapped_column(Vector(1024))
    index_error: Mapped[str | None] = mapped_column(Text)
