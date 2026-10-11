"""Shared request/response contract for question image references."""

import uuid

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QuestionFigure(BaseModel):
    """题目图片引用：指向已存储的 artifact 路径，并标注它是题干还是解答图。

    option_label 仅在题干图对应某个纯图片选项（A—H）时出现；无字段的旧图保持兼容。
    """

    model_config = ConfigDict(extra="forbid")

    artifact_id: uuid.UUID
    path: str = Field(min_length=1, max_length=2048)
    role: Literal["stem", "solution"] | None = None
    option_label: (
        Literal["A", "B", "C", "D", "E", "F", "G", "H"] | None
    ) = None

    @field_validator("path")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        """去掉 path 两端空白；空串直接报错。"""
        normalized = value.strip()
        if not normalized:
            raise ValueError("path must not be blank")
        return normalized
