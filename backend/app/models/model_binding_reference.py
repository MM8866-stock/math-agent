"""绑定引用与检索租约。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelBindingReference(Base):
    """绑定引用/租约：记录某用途当前引用的绑定与提供方版本，search 类型带过期时间。"""
    __tablename__ = "model_binding_references"
    __table_args__ = (
        UniqueConstraint(
            "binding_id",
            "owner_type",
            "owner_id",
            name="uq_model_binding_references_owner",
        ),
        CheckConstraint(
            "owner_type IN ('import_job', 'import_batch', 'rebuild', 'search')",
            name="ck_model_binding_references_owner_type",
        ),
        CheckConstraint(
            "(owner_type = 'search') = (expires_at IS NOT NULL)",
            name="ck_model_binding_references_search_ttl",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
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
    owner_type: Mapped[str] = mapped_column(String(32), nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    execution_token: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
