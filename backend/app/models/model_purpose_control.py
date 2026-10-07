"""每个模型用途的权威控制行。"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, String, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelPurposeMode(str, enum.Enum):
    """用途运行模式枚举：legacy 用旧配置、managed 指向受管绑定、disabled 关闭该用途。"""
    legacy = "legacy"
    managed = "managed"
    disabled = "disabled"


KNOWN_MODEL_PURPOSES = (
    "question_embedding",
    "llm_analyzer",
    "llm_auditor",
    "mineru_ocr",
)


class ModelPurposeControl(Base):
    """按用途一行的权威控制记录：模式、代次、语料版本与当前生效绑定指针。"""
    __tablename__ = "model_purpose_controls"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('legacy', 'managed', 'disabled')",
            name="ck_model_purpose_controls_mode",
        ),
        CheckConstraint("generation >= 0", name="ck_model_purpose_controls_generation"),
        CheckConstraint(
            "corpus_revision >= 0",
            name="ck_model_purpose_controls_corpus_revision",
        ),
        CheckConstraint(
            "(mode <> 'managed' OR active_binding_id IS NOT NULL) AND "
            "(mode <> 'legacy' OR active_binding_id IS NULL)",
            name="ck_model_purpose_controls_pointer_mode",
        ),
    )

    purpose: Mapped[str] = mapped_column(String(64), primary_key=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False)
    generation: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    corpus_revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    active_binding_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_bindings.id", ondelete="RESTRICT"),
        nullable=True,
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
