"""Shared request/response contract for question image references."""

import uuid

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QuestionFigure(BaseModel):
    """题目图片引用：指向已存储的 artifact 路径，并标注它是题干还是解答图。"""
    model_config = ConfigDict(extra="forbid")

    artifact_id: uuid.UUID
    path: str = Field(min_length=1, max_length=2048)
    role: Literal["stem", "solution"] | None = None

    @field_validator("path")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        """去掉 path 两端空白；空串直接报错。"""
        normalized = value.strip()
        if not normalized:
            raise ValueError("path must not be blank")
        return normalized
