"""上海高三题位专项多日提分讲义的请求与响应契约。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.learning_insights import MistakeFigure

HandoutBand = Literal[
    "fill_1_8",
    "fill_9_12",
    "choice_13_16",
    "subj_17_19",
    "subj_20_early",
    "subj_21_early",
]


class HandoutPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="高三数学专项提分讲义", min_length=1, max_length=120)
    days: int = Field(default=7, strict=True, ge=1, le=14)
    target_bands: list[HandoutBand] = Field(min_length=1, max_length=6)
    knowledge_ids: list[str] = Field(default_factory=list, max_length=10)
    truncate_final_subquestion: bool = True
    exclude_done: bool = True
    region_filter: str | None = Field(default="上海", max_length=64)


class HandoutQuestionItem(BaseModel):
    question_id: UUID
    band: HandoutBand
    band_label: str
    question_type: str
    source_paper: str
    region: str | None
    exam_year: int | None
    question_no: str | None
    stem_student: str
    truncated_third_part: bool
    answer_text: str | None
    solution_text: str | None
    stem_figures: list[MistakeFigure] = Field(default_factory=list)


class HandoutDayPlan(BaseModel):
    day: int
    label: str
    is_checkpoint: bool
    minutes: int
    items: list[HandoutQuestionItem]


class HandoutPlanResponse(BaseModel):
    title: str
    student_name: str
    days: int
    total_questions: int
    excluded_done_count: int
    region_fallback: bool
    shortfall_notes: list[str]
    schedule: list[HandoutDayPlan]
