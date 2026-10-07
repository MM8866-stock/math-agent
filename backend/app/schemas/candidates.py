"""候选题审核请求模型。"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from app.schemas.figures import QuestionFigure


class CandidatePatch(BaseModel):
    version: int = Field(ge=1)
    question_type: str | None = None
    stem_text: str | None = None
    options_json: Any | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    formulas: Any | None = None
    figures: list[QuestionFigure] | None = None


class ReviewAction(BaseModel):
    version: int = Field(ge=1)
    question_version: int | None = Field(default=None, ge=1)
    bundle_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    content_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

class DuplicateLink(ReviewAction):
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


class ReviewBatchItem(ReviewAction):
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
    action: Literal["approve", "reject", "delete"]
    items: list[ReviewBatchItem] = Field(min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_rejection(self):
        if self.action == "reject":
            self.reason = RejectCandidate.nonempty_reason(self.reason or "")
        return self


class FigureSupplement(BaseModel):
    version: int = Field(ge=1)
    source_part_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    rect: list[float] = Field(min_length=4, max_length=4)
    reason: str = Field(default="", max_length=4000)
    bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
