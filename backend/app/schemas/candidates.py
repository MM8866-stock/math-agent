"""候选题审核请求模型。"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.figures import QuestionFigure


class CandidatePatch(BaseModel):
    """候选题内容局部更新请求，必须带乐观锁 version。"""
    version: int = Field(ge=1)
    question_type: str | None = None
    stem_text: str | None = None
    options_json: Any | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    formulas: Any | None = None
    figures: list[QuestionFigure] | None = None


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
    """拒绝候选题，可附带拒绝理由。"""
    reason: str = Field(default="", max_length=4000)


class ReviewBatchItem(ReviewAction):
    """批量审核中的单条候选题（id + 该条的并发校验字段）。"""
    id: uuid.UUID


class ReviewBatch(BaseModel):
    """批量审核请求：动作三选一，一次最多 100 条候选题。"""
    action: Literal["approve", "reject", "delete"]
    items: list[ReviewBatchItem] = Field(min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=4000)


class FigureSupplement(BaseModel):
    """补充裁剪图片的请求：给出源分块、裁剪矩形与包哈希做并发校验。"""
    version: int = Field(ge=1)
    source_part_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    rect: list[float] = Field(min_length=4, max_length=4)
    reason: str = Field(default="", max_length=4000)
    bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class RecognitionReviewSummary(BaseModel):
    """只读识别建议摘要；一致或复核成功均不是批准。"""
    comparison_status: Literal['agreed', 'conflicted', 'incomplete']
    recheck_status: Literal['not_needed', 'claimed', 'succeeded', 'uncertain', 'failed', 'outcome_unknown']
    unresolved_count: int = Field(ge=0)
    suggestion_source: Literal['a', 'b', 'recheck'] | None = None
    evidence_path: str
