"""共享题库题目请求模型。"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.figures import QuestionFigure


class QuestionPatch(BaseModel):
    """题目局部更新请求：必须带乐观锁 version，只提交需要改的字段。"""
    model_config = ConfigDict(extra="forbid")

    version: int = Field(ge=1)
    question_type: str | None = None
    stem_text: str | None = None
    options_json: Any | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    formulas: Any | None = None
    figures: list[QuestionFigure] | None = None
    subject: str | None = Field(default=None, max_length=64)
    stage: str | None = Field(default=None, max_length=64)
    grade: str | None = Field(default=None, max_length=64)
    knowledge_points: Any | None = None
    difficulty_score: int | None = None
    difficulty_label: str | None = Field(default=None, max_length=64)

    @field_validator("stem_text", "subject")
    @classmethod
    def require_non_blank(cls, value: str | None) -> str | None:
        """题干与学科不允许是纯空白；通过后返回去空白后的值。"""
        if value is not None and not value.strip():
            raise ValueError("value must not be blank")
        return value.strip() if value is not None else None
