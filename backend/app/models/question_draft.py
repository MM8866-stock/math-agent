"""question_drafts table — question candidates from splitting, before publish."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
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
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionType(str, enum.Enum):
    """草稿题型枚举。

    用途:
        描述切题和审核后的题型；unknown 表示仍需人工确认。
    """

    # unknown 保留给 OCR/切题不确定的草稿，进入审核后再由人工或分类服务修正。
    choice = "choice"
    fill_blank = "fill_blank"
    subjective = "subjective"
    proof = "proof"
    unknown = "unknown"


class BindingStatus(str, enum.Enum):
    """草稿与 OCR 来源块的绑定质量。

    用途:
        决定来源定位可信度、低置信提示和审核优先级。
    """

    # binding_status 描述草稿和 OCR 块的来源匹配质量，影响审核优先级和源定位可信度。
    success = "success"
    low_confidence = "low_confidence"
    failed = "failed"


class LlmStatus(str, enum.Enum):
    """单题 LLM 纠错状态。

    用途:
        记录人工触发的建议式纠错任务是否已完成、失败或跳过。
    """

    # LLM 纠错以建议模式运行，状态只记录纠错任务结果，不等同于人工审核状态。
    pending = "pending"
    correcting = "correcting"
    corrected = "corrected"
    failed = "failed"
    skipped = "skipped"


class ReviewStatus(str, enum.Enum):
    """草稿审核生命周期状态。

    用途:
        控制草稿是否仍可编辑、是否已发布、是否被拆分/合并/删除。
    """

    # review_status 是草稿生命周期：待审、已修、拒绝、发布、拆分、合并或删除。
    pending = "pending"
    corrected = "corrected"
    rejected = "rejected"
    published = "published"
    split = "split"
    merged = "merged"
    deleted = "deleted"


class ClassificationStatus(str, enum.Enum):
    """知识点和难度自动分类任务状态。

    用途:
        表示分类服务本身是否产出建议、被确认、跳过或失败。
    """

    # classification_status 记录知识点/难度自动分类任务本身是否成功。
    pending = "pending"
    suggested = "suggested"
    confirmed = "confirmed"
    skipped = "skipped"
    failed = "failed"


class ContentStatus(str, enum.Enum):
    """草稿内容质量状态。

    用途:
        表示题干、答案、解析等内容是否可发布入库。
    """

    # content_status 表示题干、答案、解析是否可入库，是发布前的内容质量闸门。
    pending = "pending"
    needs_review = "needs_review"
    ready = "ready"
    rejected = "rejected"
    published = "published"


class MetadataStatus(str, enum.Enum):
    """草稿元数据确认状态。

    用途:
        表示知识点和难度是否被人工确认，影响发布模式校验。
    """

    # metadata_status 表示知识点和难度是否被人工确认，是发布模式校验的重要依据。
    pending = "pending"
    suggested = "suggested"
    confirmed = "confirmed"
    skipped = "skipped"
    failed = "failed"


class QuestionDraft(Base):
    """切题后、发布前的题目草稿。

    字段说明:
        file_id/tenant_id: 题目来源文件和租户归属。
        stem/options/answer/solution/question_type: 可人工编辑的题目内容。
        source_pages/source_block_ids: 从 OCR 块绑定得到的溯源信息。
        classification_* / metadata_status: 自动分类和人工确认状态。
        confidence/binding_*: 切题与来源定位质量信号。
        version: 审核页乐观锁版本。
    """

    __tablename__ = "question_drafts"
    __table_args__ = (
        Index("idx_drafts_file_status", "file_id", "review_status"),
        Index("idx_drafts_tenant", "tenant_id", "created_at"),
        Index("idx_drafts_confidence", "file_id", "confidence"),
        Index("idx_drafts_hashes", "tenant_id", "stem_hash", "content_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)

    # --- 题目内容：从切题生成，审核页可人工修订 ---
    question_no: Mapped[int | None] = mapped_column(Integer)
    raw_markdown: Mapped[str | None] = mapped_column(Text)
    stem_text: Mapped[str | None] = mapped_column(Text)
    options_json: Mapped[dict | None] = mapped_column(JSONB)  # {"A":"...","B":"..."} or null
    answer_text: Mapped[str | None] = mapped_column(Text)
    solution_text: Mapped[str | None] = mapped_column(Text)
    question_type: Mapped[QuestionType | None] = mapped_column(
        Enum(QuestionType, name="question_type_enum")
    )
    stem_hash: Mapped[str | None] = mapped_column(String(64))
    content_hash: Mapped[str | None] = mapped_column(String(64))

    # --- 来源追踪：绑定 OCR 块后回填，用于审核页查看原文和图片 ---
    source_pages: Mapped[dict | None] = mapped_column(JSONB)  # [{"page_no":1,"bbox":{...}}]
    source_bbox: Mapped[dict | None] = mapped_column(JSONB)
    source_block_ids: Mapped[dict | None] = mapped_column(JSONB)  # list of ocr_block UUIDs
    figures: Mapped[dict | None] = mapped_column(JSONB)  # image paths
    formulas: Mapped[dict | None] = mapped_column(JSONB)  # formula block refs

    # --- 知识点与难度：自动建议先落草稿，发布时随题目一并入库 ---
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
    classification_status: Mapped[ClassificationStatus] = mapped_column(
        Enum(ClassificationStatus, name="classification_status_enum"),
        nullable=False,
        default=ClassificationStatus.pending,
    )
    metadata_status: Mapped[MetadataStatus] = mapped_column(
        Enum(MetadataStatus, name="metadata_status_enum"),
        nullable=False,
        default=MetadataStatus.pending,
    )
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    classification_error: Mapped[str | None] = mapped_column(Text)

    # --- 置信度与绑定：决定是否需要优先复核或触发建议纠错 ---
    confidence: Mapped[float | None] = mapped_column(Float)
    binding_status: Mapped[BindingStatus | None] = mapped_column(
        Enum(BindingStatus, name="binding_status_enum"),
        default=BindingStatus.success,
    )
    binding_score: Mapped[float | None] = mapped_column(Float)
    binding_detail: Mapped[dict | None] = mapped_column(JSONB)  # per-dimension scores

    # --- LLM 纠错（建议模式）：不覆盖人工已编辑字段 ---
    need_llm_correction: Mapped[bool] = mapped_column(Boolean, default=False)
    llm_status: Mapped[LlmStatus] = mapped_column(
        Enum(LlmStatus, name="llm_status_enum"),
        default=LlmStatus.pending,
    )
    llm_suggestions: Mapped[dict | None] = mapped_column(JSONB)  # LLM output not applied

    # --- 人工编辑追踪：用于保护人工修改和审计版本变更 ---
    human_edited_fields: Mapped[dict | None] = mapped_column(JSONB)  # list of edited field names
    last_human_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- 审核状态：控制草稿是否可发布、拒绝、拆分或合并 ---
    review_status: Mapped[ReviewStatus] = mapped_column(
        Enum(ReviewStatus, name="review_status_enum"),
        nullable=False,
        default=ReviewStatus.pending,
    )
    content_status: Mapped[ContentStatus] = mapped_column(
        Enum(ContentStatus, name="content_status_enum"),
        nullable=False,
        default=ContentStatus.pending,
    )
    review_comment: Mapped[str | None] = mapped_column(Text)

    # --- 乐观锁：审核页 patch 时防止多人覆盖同一草稿 ---
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
