"""学生端的输入与输出。学生只能看到本人上传的作业，不含评分来源等教师端内部字段。"""

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.learning import Day, Label
from app.schemas.learning_grading_items import ErrorCause, GradeStatus, QuestionKind
from app.schemas.learning_insights import PitfallStat
from app.services.learning_vision_pages import MAX_PAGES

WorkKind = Literal["homework", "test"]
# uploading 上传未完成；waiting 等待老师批改；returned 老师退回；done 老师已发布结果。
WorkStatus = Literal["uploading", "waiting", "returned", "done"]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AccessCode(BaseModel):
    code: str


class Login(_Input):
    code: str = Field(max_length=32)


class Me(BaseModel):
    name: str


class DraftInput(_Input):
    request_id: UUID
    kind: WorkKind
    work_date: Day
    title: Annotated[Label, Field(max_length=120)] | None = None
    page_count: int = Field(strict=True, ge=1, le=MAX_PAGES)
    task_id: UUID | None = None


class WorkSummary(BaseModel):
    id: UUID
    status: WorkStatus
    kind: WorkKind
    work_date: date
    title: str | None
    created_at: datetime
    page_count: int
    return_note: str | None
    confirmed: bool
    task_id: UUID | None = None


class PortalTask(BaseModel):
    id: UUID
    title: str
    subject: str | None
    due_date: date | None
    status: Literal["pending", "done", "verified"]
    review_correct: int | None
    review_total: int | None
    is_redo: bool


class PortalCheatSheet(BaseModel):
    range: Literal["30d", "90d", "all"]
    works: int
    judged: int
    pitfalls: list[PitfallStat]
    positive_topics: list[str]
    sprint_note: str | None
    sprint_note_shared: bool


class WorkItem(BaseModel):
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
    error_cause: ErrorCause | None
    pitfalls: list[str]
    page: int | None
    teacher_edited: bool


class WorkDetail(WorkSummary):
    items: list[WorkItem]
    # 照片留存上线前提交的记录没有照片，页面据此隐藏缩略图与查看入口。
    photos: bool
