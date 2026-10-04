"""Persisted model configurations owned by a custom model provider."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelProviderModel(Base):
    """自定义提供方下的模型条目：按 provider_id+model_id 唯一，记录能力开关与上下文/输出上限。"""
    __tablename__ = "model_provider_models"
    __table_args__ = (
        UniqueConstraint(
            "provider_id", "model_id", name="uq_model_provider_models_provider_model"
        ),
        Index(
            "idx_model_provider_models_provider_configured",
            "provider_id",
            "is_configured",
        ),
        CheckConstraint(
            "(input_price_per_mtok_micros IS NULL)"
            " = (output_price_per_mtok_micros IS NULL)",
            name="ck_model_provider_models_price_pair",
        ),
        CheckConstraint(
            "(input_price_per_mtok_micros IS NULL"
            " OR (input_price_per_mtok_micros >= 0"
            " AND input_price_per_mtok_micros <= 1000000000))"
            " AND (output_price_per_mtok_micros IS NULL"
            " OR (output_price_per_mtok_micros >= 0"
            " AND output_price_per_mtok_micros <= 1000000000))",
            name="ck_model_provider_models_price_range",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    provider_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_providers.id", ondelete="CASCADE"),
        nullable=False,
    )
    model_id: Mapped[str] = mapped_column(String(256), nullable=False)
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    alias: Mapped[str | None] = mapped_column(String(128))
    context_window: Mapped[int] = mapped_column(Integer, nullable=False, server_default="8192")
    max_output_tokens: Mapped[int] = mapped_column(Integer, nullable=False, server_default="4096")
    thinking_levels: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default="[]"
    )
    default_thinking_level: Mapped[str | None] = mapped_column(String(32))
    supports_reasoning: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    supports_chat: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    supports_embeddings: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    supports_images: Mapped[bool | None] = mapped_column(Boolean)
    supports_documents: Mapped[bool | None] = mapped_column(Boolean)
    supports_tools: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    supports_structured_output: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    supports_temperature: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    available_for_subagents: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    capabilities: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default="{}"
    )
    source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="custom")
    is_configured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    input_price_per_mtok_micros: Mapped[int | None] = mapped_column(BigInteger)
    output_price_per_mtok_micros: Mapped[int | None] = mapped_column(BigInteger)
    price_updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
