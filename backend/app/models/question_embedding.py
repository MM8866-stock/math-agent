"""Versioned embeddings for formal questions and candidates."""

import uuid
from datetime import datetime

from pgvector.sqlalchemy import Vector
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.database import Base


class QuestionEmbedding(Base):
    """题目或候选题的向量：question_id/candidate_id 二选一，按 embedding_version 唯一并建 HNSW 余弦索引。"""
    __tablename__ = "question_embeddings"
    __table_args__ = (
        CheckConstraint(
            "(question_id IS NOT NULL) <> (candidate_id IS NOT NULL)",
            name="ck_question_embeddings_exactly_one_owner",
        ),
        CheckConstraint(
            f"embedding_dimension = {EMBEDDING_DIMENSION}",
            name=f"ck_question_embeddings_dimension_{EMBEDDING_DIMENSION}",
        ),
        Index(
            "uq_question_embeddings_question_version",
            "question_id",
            "embedding_version",
            unique=True,
            postgresql_where=text("question_id IS NOT NULL"),
        ),
        Index(
            "uq_question_embeddings_candidate_version",
            "candidate_id",
            "embedding_version",
            unique=True,
            postgresql_where=text("candidate_id IS NOT NULL"),
        ),
        Index(
            "idx_question_embeddings_question_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_where=text("question_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("questions.id", ondelete="CASCADE")
    )
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("question_candidates.id", ondelete="CASCADE"),
    )
    embedding_model: Mapped[str] = mapped_column(String(256), nullable=False)
    embedding_dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    output_dtype: Mapped[str] = mapped_column(String(32), nullable=False)
    embedding_version: Mapped[str] = mapped_column(String(256), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(
        Vector(EMBEDDING_DIMENSION), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
