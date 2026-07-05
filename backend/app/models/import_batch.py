"""import_batches table - user-facing containers for resumable imports."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ImportBatch(Base):
    """批量导入容器。

    字段说明:
        tenant_id/user_id: 批次所属租户和创建用户。
        name/description: 前端导入中心展示的批次信息。
    """

    # ImportBatch 是前端批量导入的容器，支持按批次暂停、重试和统计进度。
    __tablename__ = "import_batches"
    __table_args__ = (
        Index("idx_import_batches_tenant_updated", "tenant_id", "updated_at"),
        Index("idx_import_batches_user_updated", "user_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="file_upload", server_default="file_upload"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
