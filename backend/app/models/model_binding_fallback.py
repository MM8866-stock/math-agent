"""Approved, non-recursive fallback configuration for an LLM binding."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelBindingFallback(Base):
    """One immutable fallback target for a primary binding.

    The unique primary-binding reference is intentionally the only link between
    bindings.  A fallback cannot point to another fallback, which makes
    recursive fallback chains impossible at the persistence layer.
    """

    __tablename__ = "model_binding_fallbacks"
    __table_args__ = (
        UniqueConstraint("binding_id", name="uq_model_binding_fallbacks_binding"),
        CheckConstraint(
            "jsonb_typeof(parameters) = 'object'",
            name="ck_model_binding_fallbacks_parameters_object",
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
    model_name: Mapped[str] = mapped_column(String(256), nullable=False)
    # The service owns purpose-specific, versioned validation.  The database
    # enforces the durable JSON object shape without pretending it can validate
    # adapter-specific schemas.
    parameters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(128), nullable=False)
    output_schema_version: Mapped[str] = mapped_column(String(128), nullable=False)
    approved_by: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
