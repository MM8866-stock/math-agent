"""错题本与学情统计的输出。"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from app.schemas.learning_grading_items import ErrorCause, GradeStatus


class Topic(BaseModel):
    id: str
    name: str


class Mistake(BaseModel):
    work_id: UUID
    work_title: str | None
    work_kind: Literal["homework", "test"]
    work_date: date
    page_count: int
    index: int
    number: str
    stem: str
    answer: str | None
    reference: str | None
    status: GradeStatus
    score: float | None
    full_score: float | None
    error_cause: ErrorCause | None
    pitfalls: list[str]
    knowledge: list[str]
    topics: list[Topic]
    chapters: list[Topic]
    diagnosis: str
    advice: str
    page: int | None
    corrected: bool
    # 照片留存上线前的记录没有照片。
    photos: bool


class WeakPoint(BaseModel):
    id: str
    name: str
    chapter: Topic
    wrong: int
    total: int


class Summary(BaseModel):
    range: Literal["30d", "90d", "all"]
    works: int
    judged: int
    correct: int
    partial: int
    incorrect: int
    blank: int
    # 五类错因与 unclassified（历史结果或待补的错因）对应的错题数，只统计判为错或部分对的题。
    causes: dict[str, int]
    weak: list[WeakPoint]
