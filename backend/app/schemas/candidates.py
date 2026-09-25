"""候选题审核请求模型。"""

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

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


class ReviewBatchItem(ReviewAction):
    id: uuid.UUID


class ReviewBatch(BaseModel):
    action: Literal["approve", "reject", "delete"]
    items: list[ReviewBatchItem] = Field(min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=4000)


class FigureSupplement(BaseModel):
    version: int = Field(ge=1)
    source_part_id: str = Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    rect: list[float] = Field(min_length=4, max_length=4)
    reason: str = Field(min_length=1, max_length=4000)
    bundle_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
