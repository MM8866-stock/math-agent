"""files table — uploaded file metadata and parse status."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    SmallInteger,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class FileType(str, enum.Enum):
    """上传文件的业务类型。

    用途:
        控制后续进入 MinerU 文档解析、DOCX 转 PDF 兜底或图片解析分支。
    """

    # 文件类型直接决定后续进入 PDF/DOCX 转换还是图片解析分支。
    pdf = "pdf"
    docx = "docx"
    png = "png"
    jpg = "jpg"
    jpeg = "jpeg"
    webp = "webp"


class ParseStatus(str, enum.Enum):
    """文件导入主状态机。

    用途:
        给导入页、文件库和任务轮询接口展示文件从上传到审核/发布/失败的状态。
    """

    # parse_status 是导入文件的主状态机，前端文件库和三阶段导入页都按它展示。
    pending = "pending"
    uploaded = "uploaded"
    preprocessing = "preprocessing"
    parsing = "parsing"
    normalizing = "normalizing"
    splitting = "splitting"
    classifying = "classifying"
    llm_correcting = "llm_correcting"
    review_pending = "review_pending"
    published = "published"
    failed = "failed"
    partially_failed = "partially_failed"
    archived = "archived"


class LicenseType(str, enum.Enum):
    """题源授权类型。

    用途:
        发布正式题后继续保留授权边界，供题库使用和合规筛选参考。
    """

    # 授权类型会随题目发布进入正式题库，用于后续使用范围判断。
    self = "self"
    adapted = "adapted"
    reference = "reference"


class File(Base):
    """上传文件记录。

    字段说明:
        tenant_id/user_id: 多租户和用户归属。
        import_batch_id: 批量导入时所属批次。
        storage_path/content_hash: 原文件存储路径和重复上传识别 hash。
        parse_status/error_*: 文件级导入状态和最终错误原因。
    """

    __tablename__ = "files"
    __table_args__ = (
        Index("idx_files_tenant_status", "tenant_id", "parse_status"),
        Index("idx_files_user", "user_id", "created_at"),
        Index("idx_files_content_hash", "tenant_id", "content_hash"),
        Index("idx_files_import_batch", "import_batch_id", "updated_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    import_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_batches.id")
    )
    filename: Mapped[str] = mapped_column(String(512), nullable=False)
    file_type: Mapped[FileType] = mapped_column(
        Enum(FileType, name="file_type_enum"), nullable=False
    )
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    # content_hash 记录原文件 hash，用于重复上传识别，不参与题目内容去重。
    content_hash: Mapped[str | None] = mapped_column(String(64))
    subject: Mapped[str | None] = mapped_column(String(64))
    stage: Mapped[str | None] = mapped_column(String(64))
    grade: Mapped[str | None] = mapped_column(String(64))
    total_pages: Mapped[int | None] = mapped_column()
    parse_status: Mapped[ParseStatus] = mapped_column(
        Enum(ParseStatus, name="parse_status_enum"),
        nullable=False,
        default=ParseStatus.pending,
    )
    source_name: Mapped[str | None] = mapped_column(String(256))
    source_year: Mapped[int | None] = mapped_column(SmallInteger)
    source_region: Mapped[str | None] = mapped_column(String(64))
    license_type: Mapped[LicenseType | None] = mapped_column(
        Enum(LicenseType, name="license_type_enum")
    )
    # 错误字段是给文件库和导入页展示的最终失败原因，任务失败时同步写入。
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    failed_pages: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
