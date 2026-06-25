"""Quality issues detected during question ingestion."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, String, Text, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class IngestionIssueSeverity(str, enum.Enum):
    """导入质检问题严重程度。

    用途:
        决定前端提示强度；warning/error 会引导人工优先复核。
    """

    # severity 决定问题在导入页/审核页里的提示强度，不直接阻断入库。
    info = "info"
    warning = "warning"
    error = "error"


class IngestionIssueStatus(str, enum.Enum):
    """导入质检问题处理状态。

    用途:
        支持人工把问题标记为已解决或忽略，同时保留审计记录。
    """

    # issue 可被人工处理为已解决或忽略，保留质量审计记录。
    open = "open"
    resolved = "resolved"
    ignored = "ignored"


class QuestionIngestionIssue(Base):
    """题目导入过程发现的质量问题。

    字段说明:
        file_id/draft_id/stage: 问题归属和发现阶段。
        issue_type/severity/message/details: 问题类型、提示级别和可展示细节。
    """

    # 解析质量问题按文件和草稿记录，承接缺答案、低置信、分类失败等提示。
    __tablename__ = "question_ingestion_issues"
    __table_args__ = (
        Index("idx_ingestion_issues_file_stage", "file_id", "stage"),
        Index("idx_ingestion_issues_draft_status", "draft_id", "status"),
        Index("idx_ingestion_issues_type", "issue_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id", ondelete="CASCADE"), nullable=False
    )
    draft_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("question_drafts.id", ondelete="CASCADE")
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    issue_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[IngestionIssueSeverity] = mapped_column(
        Enum(IngestionIssueSeverity, name="ingestion_issue_severity_enum"),
        nullable=False,
        default=IngestionIssueSeverity.warning,
    )
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[IngestionIssueStatus] = mapped_column(
        Enum(IngestionIssueStatus, name="ingestion_issue_status_enum"),
        nullable=False,
        default=IngestionIssueStatus.open,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
