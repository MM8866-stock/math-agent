"""question_lineage table — tracks all changes to published questions."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum, ForeignKey, Index, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class LineageAction(str, enum.Enum):
    """正式题变更动作类型。

    用途:
        描述题目创建、编辑、拆分、合并或删除等审计动作。
    """

    # lineage 记录正式题从创建、编辑到拆合并/删除的业务动作。
    created = "created"
    edited = "edited"
    split_from = "split_from"
    merged_from = "merged_from"
    deleted = "deleted"


class QuestionLineage(Base):
    """正式题变更审计记录。

    字段说明:
        question_id/draft_id: 变更涉及的正式题和来源草稿。
        action/changed_by/changes: 变更动作、操作者和字段级 diff。
    """

    # 正式题变更审计表，保留来源草稿和字段级 before/after diff。
    __tablename__ = "question_lineage"
    __table_args__ = (
        Index("idx_lineage_question", "question_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("questions.id"), nullable=False
    )
    draft_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    action: Mapped[LineageAction] = mapped_column(
        Enum(LineageAction, name="lineage_action_enum"), nullable=False
    )
    changed_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    changes: Mapped[dict | None] = mapped_column(JSONB)  # field-level before/after diff

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
