"""Versioned purpose-to-model bindings."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, ForeignKeyConstraint, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelBindingStatus(str, enum.Enum):
    """绑定状态枚举：草稿/测试中/就绪/重建中/切换中/生效/失败/退役。"""
    draft = "draft"
    testing = "testing"
    ready = "ready"
    rebuilding = "rebuilding"
    switching = "switching"
    active = "active"
    failed = "failed"
    retired = "retired"


class ModelBinding(Base):
    """用途到模型绑定的版本化配置：按用途+配置版本唯一、embedding_version 全局唯一，同一用途至多一条 active。"""
    __tablename__ = "model_bindings"
    __table_args__ = (
        UniqueConstraint(
            "purpose", "config_version", name="uq_model_bindings_purpose_version"
        ),
        UniqueConstraint(
            "embedding_version", name="uq_model_bindings_embedding_version"
        ),
        CheckConstraint(
            "config_version > 0", name="ck_model_bindings_config_version_positive"
        ),
        CheckConstraint(
            "embedding_namespace_state IN ('trusted', 'quarantined')",
            name="ck_model_bindings_embedding_namespace_state",
        ),
        CheckConstraint(
            "vector_storage_state IN ('available', 'cleaning', 'cleaned')",
            name="ck_model_bindings_vector_storage_state",
        ),
        # ``embedding_version`` remains non-null for backwards compatibility.
        # Non-vector bindings deliberately use a virtual namespace so they can
        # never be confused with a question-vector storage namespace.  Keep
        # custom purposes unconstrained: historic deployments use extensions
        # beyond the four built-in purposes.
        CheckConstraint(
            "purpose NOT IN ('llm_analyzer', 'llm_auditor', 'mineru_ocr') "
            "OR embedding_version = 'none:' || purpose || ':' || id::text",
            name="ck_model_bindings_non_vector_namespace",
        ),
        Index(
            "uq_model_bindings_active_purpose",
            "purpose",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        ForeignKeyConstraint(
            ["provider_revision_id", "provider_id"],
            ["model_provider_revisions.id", "model_provider_revisions.provider_id"],
            name="fk_model_bindings_revision_provider",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_providers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    provider_revision_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        nullable=False,
    )
    migration_evidence: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    model_name: Mapped[str] = mapped_column(String(256), nullable=False)
    parameters: Mapped[dict] = mapped_column(JSONB, nullable=False)
    embedding_version: Mapped[str] = mapped_column(
        String(256),
        nullable=False,
        default=lambda: f"question-v1:binding:{uuid.uuid4()}",
        server_default=text("'question-v1:binding:' || gen_random_uuid()::text"),
    )
    embedding_namespace_state: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="trusted",
        server_default="trusted",
    )
    config_version: Mapped[int] = mapped_column(Integer, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    status: Mapped[ModelBindingStatus] = mapped_column(
        PGEnum(
            ModelBindingStatus,
            name="model_binding_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default="draft",
    )
    test_run_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    effective_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rollback_protected_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    cleanup_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cleaned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    vector_storage_state: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="available",
        server_default="available",
    )
    created_by: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    updated_by: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
