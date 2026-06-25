"""questions table — published (formal) questions with full-text search."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Computed,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.file import LicenseType
from app.models.question_draft import ContentStatus, MetadataStatus, QuestionType


class QualityStatus(str, enum.Enum):
    """正式题质量状态。

    用途:
        questions 表只保存正式题资产，当前用 published/deleted 控制可用性。
    """

    # 正式题库当前只保留“已发布/已删除”，草稿态不会进入 questions 表。
    published = "published"
    deleted = "deleted"


class Question(Base):
    """正式题库题目。

    字段说明:
        subject/stage/grade/question_type: 题库筛选和组卷基础分类。
        stem/options/answer/solution: 正式题面内容。
        source_*: 从草稿发布时固化的来源追踪信息。
        knowledge_points/difficulty_*: 分类服务和人工确认后的元数据。
        version: 后续正式题编辑的乐观锁版本。
    """

    __tablename__ = "questions"
    __table_args__ = (
        Index("idx_questions_tenant_subject", "tenant_id", "subject", "question_type"),
        Index("idx_questions_hashes", "tenant_id", "stem_hash", "content_hash"),
        Index(
            "idx_questions_stem_tsv",
            "stem_tsv",
            postgresql_using="gin",
        ),
        # 局部唯一索引在迁移里创建，用来阻止同一草稿重复发布成多道正式题。
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)

    # --- 基础分类：题库检索、筛选和组卷的高频条件 ---
    subject: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(64))
    grade: Mapped[str | None] = mapped_column(String(64))
    question_type: Mapped[QuestionType] = mapped_column(
        Enum(QuestionType, name="question_type_enum", create_type=False),
        nullable=False,
    )
    stem_hash: Mapped[str | None] = mapped_column(String(64))
    content_hash: Mapped[str | None] = mapped_column(String(64))

    # --- 正式题面：从已审核草稿复制而来，作为题库展示和搜索主内容 ---
    stem_text: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[dict | None] = mapped_column(JSONB)
    answer_text: Mapped[str | None] = mapped_column(Text)
    solution_text: Mapped[str | None] = mapped_column(Text)

    # --- 来源追踪：保留原文件、草稿、页码和图片，便于回溯 OCR 依据 ---
    source_file_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id")
    )
    source_draft_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    source_pages: Mapped[dict | None] = mapped_column(JSONB)
    source_bbox: Mapped[dict | None] = mapped_column(JSONB)
    figures: Mapped[dict | None] = mapped_column(JSONB)
    formulas: Mapped[dict | None] = mapped_column(JSONB)

    # --- 知识点与难度：发布时固化，后续用于筛选、组卷和质量审计 ---
    primary_topic_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("topics.id")
    )
    knowledge_points: Mapped[dict | None] = mapped_column(JSONB)
    difficulty: Mapped[int | None] = mapped_column(Integer)
    difficulty_score: Mapped[int | None] = mapped_column(Integer)
    difficulty_label: Mapped[str | None] = mapped_column(String(64))
    difficulty_meta: Mapped[dict | None] = mapped_column(JSONB)
    difficulty_rubric_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("difficulty_rubrics.id")
    )
    classification_status: Mapped[str | None] = mapped_column(String(32))
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    metadata_status: Mapped[MetadataStatus | None] = mapped_column(
        Enum(MetadataStatus, name="metadata_status_enum", create_type=False)
    )

    # --- 质量与授权：控制正式题是否可用以及使用边界 ---
    quality_status: Mapped[QualityStatus] = mapped_column(
        Enum(QualityStatus, name="quality_status_enum"),
        nullable=False,
        default=QualityStatus.published,
    )
    content_status: Mapped[ContentStatus | None] = mapped_column(
        Enum(ContentStatus, name="content_status_enum", create_type=False)
    )
    license_type: Mapped[LicenseType | None] = mapped_column(
        Enum(LicenseType, name="license_type_enum", create_type=False)
    )

    # --- 审计字段：记录创建者、审核者和通过时间 ---
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- 全文搜索：数据库生成列，覆盖题干和答案，供题库关键词检索 ---
    stem_tsv = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', coalesce(stem_text, '')) || "
            "to_tsvector('simple', coalesce(answer_text, ''))",
            persisted=True,
        ),
    )

    # --- 乐观锁：正式题后续编辑时避免覆盖并发修改 ---
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
