"""Capability-bounded admin inputs to the textbook batch service."""

import uuid
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator


class BatchSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)

    @field_validator("question_ids")
    @classmethod
    def unique_ids(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("题目列表不能重复")
        return values


class BatchStart(BatchSelection):
    idempotency_key: Annotated[str, StringConstraints(
        min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$",
    )]


class BatchPause(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paused: bool = Field(strict=True)
