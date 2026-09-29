"""Shared request/response contract for question image references."""

import uuid

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class QuestionFigure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    artifact_id: uuid.UUID
    path: str = Field(min_length=1, max_length=2048)
    role: Literal["stem", "solution"] | None = None

    @field_validator("path")
    @classmethod
    def normalize_path(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("path must not be blank")
        return normalized
