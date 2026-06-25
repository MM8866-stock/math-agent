"""topics table - reusable subject knowledge points."""

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class Topic(Base):
    """可复用知识点字典项。

    字段说明:
        subject/chapter/name: 学科、章节和知识点名称。
        sort_order/is_active: 前端排序和是否参与分类/筛选。
    """

    # Topic 是可复用知识点字典，分类服务和前端筛选共用同一套数据。
    __tablename__ = "topics"
    __table_args__ = (
        UniqueConstraint("subject", "chapter", "name", name="uq_topics_subject_chapter_name"),
        Index("idx_topics_subject_sort", "subject", "sort_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subject: Mapped[str] = mapped_column(String(64), nullable=False, default="math")
    chapter: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
