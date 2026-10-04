"""Terminal single-entity embedding refresh failures."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class EmbeddingRefreshFailure(Base):
    """单个题目/候选题的终态向量刷新失败记录：同一作用域+指纹未解决时唯一。"""
    __tablename__ = "embedding_refresh_failures"
    __table_args__ = (
        CheckConstraint(
            "(question_id IS NOT NULL) <> (candidate_id IS NOT NULL)",
            name="ck_embedding_refresh_failures_exactly_one_owner",
        ),
        Index(
            "uq_embedding_refresh_failures_question_scope",
            "question_id",
            "binding_id",
            "provider_revision_id",
            "content_fingerprint",
            "embedding_version",
            unique=True,
            postgresql_where=text(
                "question_id IS NOT NULL AND resolved_at IS NULL"
            ),
        ),
        Index(
            "uq_embedding_refresh_failures_candidate_scope",
            "candidate_id",
            "binding_id",
            "provider_revision_id",
            "content_fingerprint",
            "embedding_version",
            unique=True,
            postgresql_where=text(
                "candidate_id IS NOT NULL AND resolved_at IS NULL"
            ),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("questions.id", ondelete="CASCADE"),
    )
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("question_candidates.id", ondelete="CASCADE"),
    )
    binding_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_bindings.id", ondelete="RESTRICT"),
        nullable=False,
    )
    provider_revision_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_provider_revisions.id", ondelete="RESTRICT"),
        nullable=False,
    )
    content_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding_version: Mapped[str] = mapped_column(String(256), nullable=False)
    error_code: Mapped[str] = mapped_column(String(64), nullable=False)
    error_detail: Mapped[str | None] = mapped_column(Text)
    failed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
