"""学生端的输入与输出。学生只能看到本人上传的作业，不含评分来源等教师端内部字段。"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.learning import Day, Label
from app.schemas.learning_grading_items import GradeStatus, QuestionKind
from app.services.learning_vision_pages import MAX_PAGES

WorkKind = Literal["homework", "test"]
WorkStatus = Literal["processing", "ready", "failed", "confirmed"]
# 浏览器压缩后的单张 JPEG 远小于此值，上限只用于在解码前拒绝异常输入。
_Image = Annotated[str, StringConstraints(min_length=1, max_length=12 * 1024 * 1024, pattern=r"^[A-Za-z0-9+/]+={0,2}$")]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccessCode(BaseModel):
    code: str


class Login(_Input):
    code: str = Field(max_length=32)


class Me(BaseModel):
    name: str


class WorkInput(_Input):
    request_id: UUID
    kind: WorkKind
    work_date: Day
    title: Annotated[Label, Field(max_length=120)] | None = None
    images: list[_Image] = Field(min_length=1, max_length=MAX_PAGES)


class WorkSummary(BaseModel):
    id: UUID
    status: WorkStatus
    kind: WorkKind
    work_date: date
    title: str | None
    created_at: datetime
    page_count: int
    error: str | None


class WorkItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    number: str
    stem: str
    kind: QuestionKind
    answer: str | None
    reference: str | None
    full_score: float | None
    score: float | None
    status: GradeStatus
    diagnosis: str
    advice: str
    knowledge: list[str]


class WorkDetail(WorkSummary):
    items: list[WorkItem]
