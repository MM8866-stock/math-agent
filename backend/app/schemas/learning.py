"""学情档案的输入与输出。未出分用 null 表示，零分是有效成绩。"""

from datetime import date
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints,
    model_validator,
)


def _hundredths(value: float) -> float:
    if round(value, 2) != value:
        raise ValueError("最多保留两位小数")
    return value


def _calendar_date(value: object) -> object:
    # Pydantic 默认也接受时间戳和零点时间，此处只接收日历日期。
    if type(value) is date or (isinstance(value, str) and len(value) == 10
                               and value[4] == value[7] == "-"):
        return value
    raise ValueError("日期格式应为 YYYY-MM-DD")


Day = Annotated[date, BeforeValidator(_calendar_date)]
Amount = Annotated[
    float, Field(strict=True, ge=0, le=100_000, allow_inf_nan=False), AfterValidator(_hundredths),
]
Count = Annotated[int, Field(strict=True, ge=1, le=1_000_000)]
Version = Annotated[int, Field(strict=True, ge=1)]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, pattern=r"^[^\x00]+$")]
Subject = Annotated[Label, Field(max_length=40)]


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)


class StudentInput(_Fields):
    name: Label = Field(max_length=80)
    school: Label | None = Field(default=None, max_length=120)
    class_name: Label | None = Field(default=None, max_length=80)
    term: Label | None = Field(default=None, max_length=80)
    target_rate: Amount = Field(le=100)


class StudentUpdate(StudentInput):
    version: Version


class Student(StudentUpdate):
    id: UUID
    access_enabled: bool


class Score(_Fields):
    subject: Subject
    score: Amount | None
    full_score: Amount = Field(gt=0)
    class_rank: Count | None = None
    grade_rank: Count | None = None
    class_average: Amount | None = None

    @model_validator(mode="after")
    def check_scores(self) -> Self:
        if any(n is not None and n > self.full_score for n in (self.score, self.class_average)):
            raise ValueError("得分和班级均分不能超过满分")
        return self


class ExamInput(_Fields):
    name: Label = Field(max_length=120)
    exam_date: Day
    category: Label = Field(max_length=40)
    class_rank: Count | None = None
    class_size: Count | None = None
    grade_rank: Count | None = None
    grade_size: Count | None = None
    scores: list[Score] = Field(min_length=1, max_length=30)
    paper_id: UUID | None = None

    @model_validator(mode="after")
    def check_subjects_and_ranks(self) -> Self:
        if len({s.subject.casefold() for s in self.scores}) != len(self.scores):
            raise ValueError("同一场考试中不能重复录入同一学科")
        for row in (self, *self.scores):
            if row.class_rank and self.class_size and row.class_rank > self.class_size:
                raise ValueError("班级名次不能超过班级人数")
            if row.grade_rank and self.grade_size and row.grade_rank > self.grade_size:
                raise ValueError("年级名次不能超过年级人数")
        return self


class ExamUpdate(ExamInput):
    version: Version


class Exam(ExamUpdate):
    id: UUID
    paper_title: str | None = None
    grading_id: UUID | None = None


class SourceMistakeRef(_Fields):
    work_id: UUID
    index: int = Field(strict=True, ge=0, le=1000)
    number: Label = Field(max_length=64)


class TaskInput(_Fields):
    title: Label = Field(max_length=300)
    subject: Subject | None = None
    due_date: Day | None = None
    status: Literal["pending", "done", "verified"]
    review_correct: int | None = Field(default=None, strict=True, ge=0, le=1_000_000)
    review_total: Count | None = None
    source_mistakes: list[SourceMistakeRef] | None = Field(default=None, max_length=30)
    composed_paper_id: UUID | None = None

    @model_validator(mode="after")
    def check_review(self) -> Self:
        if self.status == "verified":
            if self.review_total is None or self.review_correct is None or self.review_correct > self.review_total:
                raise ValueError("复查需要有效的正确题数和总题数")
        elif self.review_correct is not None or self.review_total is not None:
            raise ValueError("未复查的任务不能填写复查结果")
        return self


class TaskUpdate(TaskInput):
    version: Version


class Task(TaskUpdate):
    id: UUID


class StudentDetail(_Fields):
    student: Student
    exams: list[Exam]
    tasks: list[Task]
