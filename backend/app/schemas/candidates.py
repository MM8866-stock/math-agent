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
