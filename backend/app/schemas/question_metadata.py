"""题目元数据分析接口的请求模型。"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

CourseScope = Literal["hs_required", "hs_required_plus_selective"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MetadataRunCreate(_Strict):
    """发起一次分析：题目版本、课程范围与请求幂等键。"""

    question_version: int = Field(ge=1, strict=True)
    course_scope: CourseScope
    idempotency_key: str = Field(min_length=1, max_length=128, strict=True)


class MetadataBatchItem(_Strict):
    question_id: str = Field(min_length=1, max_length=64)
    version: int = Field(ge=1, strict=True)
    course_scope: CourseScope


class MetadataBatchCreate(_Strict):
    """批量发起；上限由 METADATA_BATCH_LIMIT 控制，逐题返回结果。"""

    items: list[MetadataBatchItem] = Field(min_length=1, max_length=200)
    idempotency_key: str = Field(min_length=1, max_length=64, strict=True)


class MetadataDecisionItem(_Strict):
    """单个维度的人工决策：确认、替换或跳过。"""

    dimension: Literal["knowledge", "difficulty"]
    action: Literal["confirm", "replace", "skip"]
    assessment_id: str | None = Field(default=None, max_length=64)
    reason: str | None = Field(default=None, max_length=4000)
    knowledge_entries: list[dict[str, Any]] | None = None
    difficulty_levels: dict[str, Any] | None = None

    @field_validator("reason")
    @classmethod
    def _strip_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip()

    @model_validator(mode="after")
    def _replace_requires_reason(self) -> "MetadataDecisionItem":
        if self.action == "replace" and not (self.reason or "").strip():
            raise ValueError("replace action requires a non-empty reason")
        return self


class MetadataDecisionCreate(_Strict):
    question_version: int = Field(ge=1, strict=True)
    decisions: list[MetadataDecisionItem] = Field(min_length=1, max_length=2)


class MetadataRunCancelRequest(_Strict):
    reason: str | None = Field(default=None, max_length=4000)
