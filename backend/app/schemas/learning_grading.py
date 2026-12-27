"""学情答卷的私有工作区。编辑只允许作答、分值与教师意见，禁止客户端回传题目或总分。"""

from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.learning import Amount, Day, Label, Subject, Version
from app.schemas.learning_grading_items import MAX_ITEMS, ErrorCause, GradeItem

PaperMode = Literal["full_shanghai", "obj_drill", "subj_drill", "custom"]
PageRole = Literal["question", "answer", "extra"]
Completeness = Literal["complete", "partial_reference"]


class GradingSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    version: int
    status: Literal["uploading", "submitted", "queued", "processing", "ready", "failed", "returned", "confirmed"]
    paper_id: UUID | None
    paper_title: str | None
    exam_id: UUID | None
    exam_name: str | None = None
    created_at: datetime
    error: str | None
    page_count: int
    work_kind: Literal["homework", "test"] | None
    work_date: date | None
    work_title: str | None
    published_at: datetime | None
    return_note: str | None
    task_id: UUID | None = None
    paper_mode: PaperMode | None = None
    page_roles: list[PageRole] | None = None
    completeness: Completeness = "complete"
    date_estimated: bool = False


class GradingRun(GradingSummary):
    items: list[GradeItem]


class GradeEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    index: int = Field(strict=True, ge=0, lt=MAX_ITEMS)
    answer: Annotated[str, StringConstraints(strip_whitespace=True, max_length=12_000, pattern=r"^[^\x00]*$")] | None
    full_score: Annotated[Amount, Field(gt=0)] | None
    manual_score: Amount | None
    note: Annotated[Label, Field(max_length=4000)] | None
    # 判为错或部分对时必须给出；判对或空白时忽略并清除。
    error_cause: ErrorCause | None = None

    @model_validator(mode="after")
    def validate_score(self) -> Self:
        if self.manual_score is not None and (self.full_score is None or self.manual_score > self.full_score):
            raise ValueError("人工给分需在本题满分以内")
        return self


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Version
    edits: list[GradeEdit] = Field(min_length=1, max_length=MAX_ITEMS)


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Version
    name: Label = Field(max_length=120)
    subject: Subject
    category: Label = Field(max_length=40)
    exam_date: Day
    paper_mode: PaperMode | None = None


class ReturnWork(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Version
    note: Label = Field(max_length=300)


class VersionOnly(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Version


class PendingWorks(BaseModel):
    student_id: UUID
    count: int


class GradingMetaUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: Version
    work_title: Annotated[Label, Field(max_length=120)] | None = None
    work_date: Day | None = None
    completeness: Completeness | None = None
    date_estimated: bool | None = None
    page_roles: list[PageRole] | None = None
