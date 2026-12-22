"""候选题审核请求模型。"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.question import EnglishWrittenKind
from app.schemas.figures import QuestionFigure


class CandidateFigurePatch(QuestionFigure):
    """排除重复图或移除多余图只改变候选展示；来源由服务端记账，不允许客户端伪造人工/AI 决定。"""

    duplicate_of: uuid.UUID | None = None
    duplicate_reason: str | None = Field(default=None, min_length=1, max_length=1000)
    excluded: bool | None = None
    excluded_reason: str | None = Field(default=None, min_length=1, max_length=1000)


class CandidatePatch(BaseModel):
    """候选题内容局部更新请求，必须带乐观锁 version。

    改动图像选项关联或标记/恢复重印图时需同时提供材料与内容摘要；
    常规旧文本编辑不带摘要保持兼容。
    """
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    question_type: str | None = None
    english_question_kind: EnglishWrittenKind | None = None
    stem_text: str | None = None
    options_json: Any | None = None
    answer_text: str | None = None
    analysis_text: str | None = None
    solution_text: str | None = None
    key_point_text: str | None = None
    notes_text: str | None = None
    formulas: Any | None = None
    figures: list[CandidateFigurePatch] | None = None
    bundle_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ReviewAction(BaseModel):
    """审核动作基类：携带 version 与可选的题版本/包哈希/内容哈希做并发校验。"""
    version: int = Field(ge=1)
    question_version: int | None = Field(default=None, ge=1)
    bundle_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

class DuplicateLink(ReviewAction):
    """把候选题标为与某道正式题重复。"""
    question_id: uuid.UUID


class RejectCandidate(ReviewAction):
    reason: str = Field(min_length=1, max_length=4000)

    @field_validator("reason")
    @classmethod
    def nonempty_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Rejection advice is required")
        return value


class RejectionPatch(BaseModel):
    version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=4000)
    _reason = field_validator("reason")(RejectCandidate.nonempty_reason.__func__)


class RegenerateCandidate(ReviewAction):
    reason: str | None = Field(default=None, min_length=1, max_length=4000)



class ReparseCandidate(ReviewAction):
    operation_id: uuid.UUID
    # Optional only for retransmission of an already registered operation ID.
    # New operations are required to supply the preview hash by the service.
    configuration_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    reason: str = Field(default="人工仅重解析本题", min_length=1, max_length=4000)


class CandidateAiReviewRetryRequest(BaseModel):
    """单题技术失败显式重审；操作标识用于跨终态幂等，不接收配置覆盖。"""

    model_config = ConfigDict(extra="forbid")
    operation_id: uuid.UUID


class ReviewBatchItem(ReviewAction):
    """批量审核中的单条候选题（id + 该条的并发校验字段）。"""
    id: uuid.UUID


class PaperApproval(BaseModel):
    items: list[ReviewBatchItem] = Field(default_factory=list)
    rejected_items: list[ReviewBatchItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_snapshot(self):
        # 允许空快照：本卷已经没有待审、待修复题时，这次确认只用于登记试卷正式结果。
        # 服务端仍逐项核对完整集合，提交的集合必须与卷内可处理题完全相等。
        ids = [item.id for item in [*self.items, *self.rejected_items]]
        if len(set(ids)) != len(ids):
            raise ValueError("A unique candidate snapshot is required")
        return self


class ReviewBatch(BaseModel):
    """批量审核请求：动作三选一，一次最多 100 条候选题。"""
    action: Literal["approve", "reject", "delete"]
    items: list[ReviewBatchItem] = Field(min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_rejection(self):
        if self.action == "reject":
            self.reason = RejectCandidate.nonempty_reason(self.reason or "")
        return self


class FigureSupplement(BaseModel):
    """补充裁剪图片的请求：给出源分块、裁剪矩形与包哈希做并发校验。"""
    version: int = Field(ge=1)
    source_part_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    rect: list[float] = Field(min_length=4, max_length=4)
    reason: str = Field(default="", max_length=4000)
    bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


_ImageCoordinate = Annotated[float, Field(strict=True, ge=0, le=1000)]


class SolutionFigureSelection(BaseModel):
    """当前解析图片内的有序图框，坐标是原图千分比。"""
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_part_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    image_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    rects: list[tuple[_ImageCoordinate, _ImageCoordinate, _ImageCoordinate, _ImageCoordinate]] = Field(
        max_length=32,
    )
    confirm_fewer: bool = Field(default=False, strict=True)
    reason: str = Field(min_length=1, max_length=4000)
    _reason = field_validator("reason")(RejectCandidate.nonempty_reason.__func__)


class RecognitionReviewSummary(BaseModel):
    """只读识别建议摘要；一致或复核成功均不是批准。"""
    comparison_status: Literal['agreed', 'conflicted', 'incomplete']
    recheck_status: Literal['not_needed', 'claimed', 'succeeded', 'uncertain', 'failed', 'outcome_unknown']
    unresolved_count: int = Field(ge=0)
    suggestion_source: Literal['a', 'b', 'recheck'] | None = None
    evidence_path: str
