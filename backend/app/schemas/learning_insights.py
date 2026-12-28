"""错题本与学情统计的输出与高三冲刺洞察契约。"""

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.learning_grading_items import ErrorCause, GradeStatus

MasteryStatus = Literal["todo", "corrected", "mastered"]
SourceKind = Literal["homework", "test", "exam"]
TopicHealthStatus = Literal["stubborn", "emerging", "improving", "stable", "low_sample"]
SlotZoneKey = Literal["basic_obj", "mid_obj", "hard_obj", "core_subj", "hard_subj_early", "hard_subj_final"]
SlotTier = Literal["base", "sprint", "stretch"]
SlotStability = Literal["stable", "volatile", "weak"]
BandKey = Literal["fill_1_8", "fill_9_12", "choice_13_16", "subj_17_19", "subj_20", "subj_21"]
BandHighlight = Literal["progress", "cliff", "normal"]


class Topic(BaseModel):
    id: str
    name: str


class MistakeFigure(BaseModel):
    artifact_id: str
    path: str
    role: str | None = None


class Mistake(BaseModel):
    work_id: UUID
    work_title: str | None
    work_kind: Literal["homework", "test"] | None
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
    # 照片留存上线前的记录或教师端上传的正式考试没有照片。
    photos: bool
    mastery_status: MasteryStatus = "todo"
    source_kind: SourceKind = "homework"
    exam_id: UUID | None = None
    days_open: int = 0
    stubborn: bool = False
    fail_count: int = 0
    question_id: UUID | None = None
    stem_figures: list[MistakeFigure] = Field(default_factory=list)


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


class MasteryStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: MasteryStatus


class SprintNoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sprint_note: str | None = Field(default=None, max_length=1000)
    sprint_note_shared: bool | None = None

    @field_validator("sprint_note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class SprintNoteView(BaseModel):
    sprint_note: str | None
    sprint_note_shared: bool = False


class SourceCounts(BaseModel):
    total_runs: int
    exam_runs: int
    work_runs: int


class LossSplit(BaseModel):
    recoverable_count: int
    capability_count: int
    unclassified_count: int
    recoverable_lost: float
    capability_lost: float
    scored_mistake_count: int


class PitfallStat(BaseModel):
    id: str | None
    name: str
    count: int
    recent_count: int
    sample_work_id: UUID | None
    sample_number: str | None
    sample_stem: str | None
    sample_date: date | None


class RecommendedCounts(BaseModel):
    choice: int
    fill_blank: int
    subjective: int
    proof: int


class TopicHealth(BaseModel):
    id: str | None
    taxonomy_version_id: UUID | None
    name: str
    chapter: Topic | None
    wrong: int
    total: int
    recent_wrong: int
    recent_total: int
    earlier_wrong: int
    earlier_total: int
    lost_points: float
    status: TopicHealthStatus
    priority_score: float
    recommended_difficulty: Literal["estimated_easy", "estimated_medium", "estimated_hard"] = "estimated_medium"
    recommended_counts: RecommendedCounts = Field(
        default_factory=lambda: RecommendedCounts(choice=1, fill_blank=3, subjective=2, proof=0)
    )


class ExamSlotZone(BaseModel):
    zone: SlotZoneKey
    label: str
    tier: SlotTier
    exam_count: int
    item_count: int
    avg_score: float
    avg_full: float
    avg_lost: float
    score_rate: float
    recoverable_lost: float
    capability_lost: float
    stability: SlotStability
    latest_rate: float | None = None
    prev_avg_rate: float | None = None
    rate_delta: float | None = None


class ExamSlotBreakdown(BaseModel):
    included_exams: int
    drill_runs: int = 0
    excluded_runs: int
    unmatched_items: int
    target_score: float | None
    avg_full_score: float | None
    recent_avg_score: float | None
    gap_score: float | None
    avg_recoverable_lost: float
    avg_base_mid_lost: float
    zones: list[ExamSlotZone]


class ExamMatrixRow(BaseModel):
    run_id: UUID
    exam_id: UUID | None
    name: str
    exam_date: date
    date_estimated: bool
    fill_score: float
    choice_score: float
    objective_score: float
    subjective_score: float
    total_score: float
    total_full: float
    page_count: int
    has_photos: bool
    page_roles: list[str] | None = None


class ReferenceExamRow(BaseModel):
    run_id: UUID
    name: str
    exam_date: date
    completeness: str
    judged_count: int
    estimated_score: float | None
    page_count: int
    has_photos: bool
    page_roles: list[str] | None = None


class BandCell(BaseModel):
    run_id: UUID
    exam_name: str
    score: float
    full: float
    rate: float


class BandMatrixRow(BaseModel):
    band: BandKey
    label: str
    standard_full: int
    per_exam: list[BandCell]
    total_score: float
    total_full: float
    aggregate_rate: float
    highlight: BandHighlight


class ExamDeltaSummary(BaseModel):
    first_name: str
    latest_name: str
    total_delta: float
    objective_delta: float
    subjective_delta: float


class ExamMatrix(BaseModel):
    complete_exams: list[ExamMatrixRow]
    reference_exams: list[ReferenceExamRow]
    band_matrix: list[BandMatrixRow]
    delta_summary: ExamDeltaSummary | None


class EvidenceRef(BaseModel):
    run_id: UUID
    title: str
    date: date
    page: int | None
    has_photos: bool


class EffectiveStrength(BaseModel):
    id: str | None
    name: str
    chapter: Topic | None
    status: Literal["improving", "stable"]
    evidence: list[EvidenceRef]


class ArchiveIndexRow(BaseModel):
    run_id: UUID
    date: date
    title: str
    kind_label: str
    completeness: str
    date_estimated: bool
    page_count: int
    has_photos: bool
    page_roles: list[str] | None = None
    status: str = "confirmed"
    published: bool = False


class ReviewPlanRow(BaseModel):
    period: str = Field(min_length=1, max_length=60)
    tasks: str = Field(min_length=1, max_length=300)
    target: str = Field(min_length=1, max_length=300)


class ReviewPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ReviewPlanRow] = Field(default_factory=list, max_length=12)


class SprintInsights(BaseModel):
    range: Literal["30d", "90d", "all"]
    sources: SourceCounts
    judged: int
    correct: int
    partial: int
    incorrect: int
    blank: int
    loss_split: LossSplit
    causes: dict[str, int]
    pitfalls: list[PitfallStat]
    topics: list[TopicHealth]
    exam_slots: ExamSlotBreakdown
    sprint_note: str | None
    sprint_note_shared: bool = False
    mistake_totals: dict[str, int] = Field(default_factory=dict)
    exam_matrix: ExamMatrix | None = None
    effective_strengths: list[EffectiveStrength] = Field(default_factory=list)
    archive_index: list[ArchiveIndexRow] = Field(default_factory=list)
    review_plan: list[ReviewPlanRow] = Field(default_factory=list)


class RedoMatchItem(BaseModel):
    work_id: UUID
    index: int
    original_number: str
    redo_number: str
    redo_status: GradeStatus
    current_mastery: MasteryStatus
    fail_count: int


class RedoReviewSuggestions(BaseModel):
    task_id: UUID | None
    task_title: str | None
    suggested_mastered: list[RedoMatchItem]
    repeated_failed: list[RedoMatchItem]


class RedoTarget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_id: UUID
    index: int = Field(strict=True, ge=0, le=1000)


class ApplyRedoReviewInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mastered: list[RedoTarget] = Field(default_factory=list, max_length=30)
    failed: list[RedoTarget] = Field(default_factory=list, max_length=30)
