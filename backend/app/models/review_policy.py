"""Versioned review-routing policies."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, Numeric, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ReviewPolicy(Base):
    """审核路由策略的版本化快照：version 唯一，is_current 至多一行为真，各阈值约束比例区间与大小关系。"""
    __tablename__ = "review_policies"
    __table_args__ = (
        CheckConstraint(
            "auto_approve_min_confidence > provisional_min_confidence",
            name="ck_review_policies_confidence_order",
        ),
        CheckConstraint(
            "auto_duplicate_threshold > similar_candidate_threshold",
            name="ck_review_policies_duplicate_threshold_order",
        ),
        CheckConstraint(
            "auto_approve_min_confidence BETWEEN 0 AND 1 "
            "AND provisional_min_confidence BETWEEN 0 AND 1 "
            "AND random_sample_rate BETWEEN 0 AND 1 "
            "AND similar_candidate_threshold BETWEEN 0 AND 1 "
            "AND auto_duplicate_threshold BETWEEN 0 AND 1",
            name="ck_review_policies_ratio_ranges",
        ),
        Index(
            "uq_review_policies_current",
            "is_current",
            unique=True,
            postgresql_where=text("is_current = true"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    auto_approve_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    auto_approve_min_confidence: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False
    )
    provisional_min_confidence: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False
    )
    random_sample_rate: Mapped[Decimal] = mapped_column(Numeric(5, 4), nullable=False)
    duplicate_detection_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    similar_candidate_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False
    )
    auto_duplicate_threshold: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False
    )
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    created_by: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
