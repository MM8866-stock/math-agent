"""Immutable artifacts produced by import stages."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.import_job import ImportJobStage


class ProcessingArtifact(Base):
    """导入阶段产出的不可变处理产物：按任务+类型+版本唯一，并挂到具体文件与阶段。"""
    __tablename__ = "processing_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "import_job_id",
            "artifact_type",
            "artifact_version",
            name="uq_processing_artifacts_job_type_version",
        ),
        Index("idx_processing_artifacts_job_stage", "import_job_id", "stage"),
        Index("idx_processing_artifacts_job_type", "import_job_id", "artifact_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    import_job_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("import_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("files.id", ondelete="RESTRICT"),
        nullable=False,
    )
    stage: Mapped[ImportJobStage] = mapped_column(
        PGEnum(ImportJobStage, name="import_job_stage_enum", create_type=False),
        nullable=False,
    )
    artifact_type: Mapped[str] = mapped_column(String(64), nullable=False)
    artifact_version: Mapped[str] = mapped_column(String(64), nullable=False)
    checksum: Mapped[str | None] = mapped_column(String(64))
    artifact_metadata: Mapped[dict | None] = mapped_column("metadata", JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
