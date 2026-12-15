"""私有难度参考批次与本人盲审的独立输入、响应契约。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

CourseScope = Literal["hs_required", "hs_required_plus_selective"]
HumanGrade = Literal["easy", "medium", "hard", "uncertain"]
ReviewDisposition = Literal["usable_development", "review_required"]
OptionLabel = Literal["A", "B", "C", "D", "E", "F", "G", "H"]
CoverageAxis = Literal[
    "question_type", "knowledge", "figures", "multipart", "source", "raw_score"
]
ExclusionReason = Literal[
    "uncertain", "contaminated", "content_error", "solution_conflict"
]
COVERAGE_AXES = (
    "question_type", "knowledge", "figures", "multipart", "source", "raw_score"
)


class CreateReferenceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: UUID
    course_scope: CourseScope


class LabelInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_key: UUID
    entry_id: UUID
    content_hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    expected_version: StrictInt = Field(ge=0)
    grade: HumanGrade
    reason: StrictStr = Field(max_length=600)
    contaminated: StrictBool
    content_error: StrictBool
    solution_conflict: StrictBool

    @field_validator("reason", mode="before")
    @classmethod
    def trim_reason(cls, value: object) -> object:
        return value.strip() if isinstance(value, str) else value


class BlindOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: OptionLabel | None
    text: StrictStr


class BlindFigure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: UUID
    path: StrictStr
    role: Literal["stem", "solution"] | None
    option_label: OptionLabel | None


class BlindQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_type: Literal["choice", "fill_blank", "subjective", "proof"]
    course_scope: CourseScope
    stem_text: StrictStr | None
    options: list[BlindOption]
    answer_text: StrictStr | None
    analysis_text: StrictStr | None = None
    solution_text: StrictStr | None
    key_point_text: StrictStr | None = None
    notes_text: StrictStr | None
    formulas: list[StrictStr]
    figures: list[BlindFigure]


class CountFields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested_count: Literal[20]
    available_count: StrictInt = Field(ge=0)
    actual_count: StrictInt = Field(ge=0, le=20)
    shortfall_count: StrictInt = Field(ge=0, le=20)

    @model_validator(mode="after")
    def consistent_counts(self) -> Self:
        if (
            self.actual_count != min(20, self.available_count)
            or self.shortfall_count != 20 - self.actual_count
        ):
            raise ValueError("参考批次计数不一致")
        return self


class CoverageSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    axis: CoverageAxis
    candidate_strata_count: StrictInt = Field(ge=0)
    covered_strata_count: StrictInt = Field(ge=0)
    uncovered_strata_count: StrictInt = Field(ge=0)
    unknown_candidate_count: StrictInt = Field(ge=0)
    unknown_sample_count: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def consistent_strata(self) -> Self:
        if (
            self.covered_strata_count + self.uncovered_strata_count
            != self.candidate_strata_count
        ):
            raise ValueError("覆盖层计数不一致")
        if self.unknown_sample_count > self.unknown_candidate_count:
            raise ValueError("未知样本数超过未知候选数")
        return self


class ReferenceSummary(CountFields):
    id: UUID
    course_scope: CourseScope
    purpose: Literal["development"]
    sampling_version: Literal["reference-v1"]
    content_hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    actual_count: StrictInt = Field(ge=1, le=20)
    created_at: datetime
    coverage: list[CoverageSummary]

    @model_validator(mode="after")
    def consistent_coverage(self) -> Self:
        if tuple(row.axis for row in self.coverage) != COVERAGE_AXES:
            raise ValueError("覆盖轴缺失、重复或顺序错误")
        if any(
            row.unknown_candidate_count > self.available_count
            or row.unknown_sample_count > self.actual_count
            for row in self.coverage
        ):
            raise ValueError("未知覆盖人数超过题量")
        return self


class CreateReferenceResult(CountFields):
    result_status: Literal["empty", "partial", "complete"]
    reference_set: ReferenceSummary | None

    @model_validator(mode="after")
    def consistent_result(self) -> Self:
        expected = (
            "empty" if self.actual_count == 0
            else "complete" if self.actual_count == 20
            else "partial"
        )
        if (
            self.result_status != expected
            or (self.reference_set is None) != (self.actual_count == 0)
        ):
            raise ValueError("创建状态与参考集不一致")
        if self.reference_set is not None:
            for name in (
                "requested_count", "available_count", "actual_count", "shortfall_count"
            ):
                if getattr(self, name) != getattr(self.reference_set, name):
                    raise ValueError("内外题量不一致")
        return self


class ReviewProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    total: StrictInt = Field(ge=0, le=20)
    reviewed: StrictInt = Field(ge=0)
    unreviewed: StrictInt = Field(ge=0)
    usable_development: StrictInt = Field(ge=0)
    review_required: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def consistent_progress(self) -> Self:
        if (
            self.reviewed + self.unreviewed != self.total
            or self.usable_development + self.review_required != self.reviewed
        ):
            raise ValueError("审核进度不一致")
        return self


class LabelView(BaseModel):
    model_config = ConfigDict(extra="forbid", from_attributes=True)

    id: UUID
    version: StrictInt = Field(ge=1)
    phase: Literal["blind"]
    grade: HumanGrade
    reason: StrictStr = Field(max_length=600)
    contaminated: StrictBool
    content_error: StrictBool
    solution_conflict: StrictBool
    exclusion_reasons: list[ExclusionReason]
    disposition: ReviewDisposition
    created_at: datetime

    @model_validator(mode="after")
    def consistent_disposition(self) -> Self:
        expected = [
            name for name, present in (
                ("uncertain", self.grade == "uncertain"),
                ("contaminated", self.contaminated),
                ("content_error", self.content_error),
                ("solution_conflict", self.solution_conflict),
            ) if present
        ]
        if (
            self.exclusion_reasons != expected
            or self.disposition != (
                "review_required" if expected else "usable_development"
            )
        ):
            raise ValueError("人工标签排除状态不一致")
        return self


class BlindEntryView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    position: StrictInt = Field(ge=1, le=20)
    question: BlindQuestion
    latest_label: LabelView | None
    label_version: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def consistent_label_version(self) -> Self:
        if self.label_version != (
            0 if self.latest_label is None else self.latest_label.version
        ):
            raise ValueError("最新标注游标不一致")
        return self


class LabelResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    set_id: UUID
    entry_id: UUID
    content_hash: StrictStr = Field(pattern=r"^[0-9a-f]{64}$")
    label: LabelView
    progress: ReviewProgress


class ReferenceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reference_set: ReferenceSummary
    progress: ReviewProgress
    entries: list[BlindEntryView]

    @model_validator(mode="after")
    def consistent_entries(self) -> Self:
        if (
            len(self.entries) != self.reference_set.actual_count
            or self.progress.total != len(self.entries)
        ):
            raise ValueError("条目数与题量不一致")
        if (
            [row.position for row in self.entries]
            != list(range(1, len(self.entries) + 1))
            or len({row.id for row in self.entries}) != len(self.entries)
        ):
            raise ValueError("条目序号或ID重复")
        if any(
            row.question.course_scope != self.reference_set.course_scope
            for row in self.entries
        ):
            raise ValueError("审核课程口径不一致")
        labels = [row.latest_label for row in self.entries if row.latest_label is not None]
        if (
            self.progress.reviewed != len(labels)
            or self.progress.review_required
            != sum(row.disposition == "review_required" for row in labels)
        ):
            raise ValueError("最新标签与进度不一致")
        return self


class ReferenceList(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReferenceSummary]
    total: StrictInt = Field(ge=0)
    page: StrictInt = Field(ge=1)
    page_size: StrictInt = Field(ge=1, le=100)

    @model_validator(mode="after")
    def consistent_page(self) -> Self:
        if (
            len(self.items) > min(self.page_size, self.total)
            or len({row.id for row in self.items}) != len(self.items)
        ):
            raise ValueError("列表分页或ID重复")
        return self
