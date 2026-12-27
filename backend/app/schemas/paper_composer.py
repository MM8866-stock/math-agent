"""条件式智能组卷的严格输入和私有试卷响应结构。"""

from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    StrictInt,
    field_validator,
    model_serializer,
    model_validator,
)

from app.services.paper_composer.types import (
    DIFFICULTY_OPTIONS,
    ComposerSubject,
    CountRow,
    DifficultyOption,
    EnglishGrade,
    QuestionKind,
    ResultStatus,
)


class _ComposerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Counts(_ComposerInput):
    choice: StrictInt = Field(default=5, ge=0, le=200)
    fill_blank: StrictInt = Field(default=5, ge=0, le=200)
    subjective: StrictInt = Field(default=2, ge=0, le=200)
    proof: StrictInt = Field(default=0, ge=0, le=200)

    @model_validator(mode="after")
    def validate_total(self) -> Self:
        total = self.choice + self.fill_blank + self.subjective + self.proof
        if not 1 <= total <= 200:
            raise ValueError("总题量必须为1～200")
        return self


class ComposerConditions(_ComposerInput):
    subject: ComposerSubject = "math"
    grade: EnglishGrade | None = None
    knowledge_mode: Literal["all", "selected"] = "all"
    taxonomy_version_id: UUID | None = None
    knowledge_ids: list[str] = Field(default_factory=list)
    difficulty: DifficultyOption = "any"
    counts: Counts = Field(default_factory=Counts)
    question_ids: list[UUID] | None = None
    exclude_student_id: UUID | None = None

    @field_validator("question_ids", mode="before")
    @classmethod
    def validate_question_id_items(cls, value: Any) -> Any:
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            raise ValueError("手选题目ID必须为列表")
        if any(not isinstance(item, (str, UUID)) for item in value):
            raise ValueError("手选题目ID必须为UUID")
        return list(value)

    @model_validator(mode="after")
    def validate_knowledge_scope(self) -> Self:
        if self.knowledge_mode == "all":
            if self.taxonomy_version_id is not None or self.knowledge_ids:
                raise ValueError("全范围不接受目录或知识ID")
        elif self.taxonomy_version_id is None or not self.knowledge_ids:
            raise ValueError("指定范围必须选择目录与知识ID")

        if self.subject == "math":
            if self.grade is not None:
                raise ValueError("数学组卷不支持按来源年级筛选")
            if self.question_ids is not None:
                raise ValueError("数学组卷暂不支持手选题目锁定")
            return self

        subj_label = "物理" if self.subject == "physics" else "英语"
        if self.exclude_student_id is not None:
            raise ValueError(f"{subj_label}组卷暂不支持按学生排除已做旧题")
        if self.grade is None:
            raise ValueError(f"{subj_label}组卷必须指定年级（高一、高二或高三）")
        if self.knowledge_mode != "all" or self.taxonomy_version_id is not None or self.knowledge_ids:
            raise ValueError(f"{subj_label}组卷暂不支持知识点筛选")
        if self.difficulty != "any":
            raise ValueError(f"{subj_label}组卷暂不支持难度筛选")
        if self.counts.proof != 0:
            raise ValueError(f"{subj_label}组卷不支持证明题")
        if self.question_ids is not None:
            if "counts" not in self.model_fields_set:
                raise ValueError("指定手选题目时必须显式提供匹配的题量配额")
            if not 1 <= len(self.question_ids) <= 200:
                raise ValueError("手选题目数量必须为1～200")
            if len(set(self.question_ids)) != len(self.question_ids):
                raise ValueError("手选题目ID不能重复")
            expected_total = (
                self.counts.choice + self.counts.fill_blank + self.counts.subjective
            )
            if len(self.question_ids) != expected_total:
                raise ValueError("手选题目数量必须与题量配额总数一致")
        return self

    @model_serializer(mode="wrap")
    def _serialize_conditions(
        self, handler: SerializerFunctionWrapHandler,
    ) -> dict[str, Any]:
        data = handler(self)
        if self.exclude_student_id is None:
            data.pop("exclude_student_id", None)
        if self.subject == "math":
            data.pop("subject", None)
            data.pop("grade", None)
            data.pop("question_ids", None)
            return data
        if self.question_ids is None:
            data.pop("question_ids", None)
        return data


class GenerateInput(_ComposerInput):
    request_key: UUID
    conditions: ComposerConditions


class SaveInput(_ComposerInput):
    title: str = Field(min_length=1, max_length=120)
    preview_hash: str = Field(pattern=r"^[0-9a-f]{64}$")

    @field_validator("title", mode="before")
    @classmethod
    def trim_title(cls, value: Any) -> str:
        if not isinstance(value, str):
            raise ValueError("标题必须为文本")
        return value.strip()


class PaperItemView(BaseModel):
    id: UUID
    position: int
    snapshot_id: UUID
    source_question_id: UUID
    source_available: bool
    snapshot: dict[str, Any]


class PaperSummaryView(BaseModel):
    id: UUID
    state: Literal["preview", "saved"]
    result_status: Literal["complete", "partial"]
    title: str | None
    conditions: ComposerConditions
    counts: dict[QuestionKind, CountRow]
    preview_hash: str
    created_at: datetime
    expires_at: datetime | None
    saved_at: datetime | None


class PaperView(PaperSummaryView):
    items: list[PaperItemView]


class GenerationResult(BaseModel):
    result_status: ResultStatus
    counts: dict[QuestionKind, CountRow]
    preview: PaperView | None


class PaperListView(BaseModel):
    items: list[PaperSummaryView]
    total: int
    page: int
    page_size: int


class ComposerTaxonomyView(BaseModel):
    version_id: UUID
    version_key: str
    title: str
    content_hash: str
    course_scopes: list[str]
    entry_count: int
    status: str
    published_at: datetime | None


class ComposerTaxonomyEntryView(BaseModel):
    stable_id: str
    name: str
    category: str
    parent_stable_id: str | None
    course_scope: str | None
    aliases: list[str] | None
    description: str | None


class ComposerTaxonomyTreeView(BaseModel):
    taxonomy: ComposerTaxonomyView
    entries: list[ComposerTaxonomyEntryView]


class ComposerLimits(BaseModel):
    per_type_min: Literal[0] = 0
    per_type_max: Literal[200] = 200
    total_min: Literal[1] = 1
    total_max: Literal[200] = 200


class OptionsDTO(BaseModel):
    subject: ComposerSubject = "math"
    stage: Literal["high_school"] = "high_school"
    question_types: list[QuestionKind]
    limits: ComposerLimits = Field(default_factory=ComposerLimits)
    taxonomies: list[ComposerTaxonomyTreeView]
    difficulty_options: list[DifficultyOption] = Field(default_factory=lambda: list(DIFFICULTY_OPTIONS))
    scales: list[Any] = Field(default_factory=list)


class ComposerIdentityView(BaseModel):
    user_id: UUID
    role: Literal["user", "admin"]
