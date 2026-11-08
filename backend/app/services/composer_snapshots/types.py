"""Frozen capture results, separate from live-question DTOs."""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID


@dataclass(frozen=True)
class CopiedImage:
    id: UUID
    mime_type: str
    size_bytes: int
    sha256: str
    storage_key: str


@dataclass(frozen=True)
class CapturedFigure:
    id: UUID
    position: int
    role: Literal["stem", "solution"] | None
    option_label: str | None
    mime_type: str
    size_bytes: int
    sha256: str
    storage_key: str


@dataclass(frozen=True)
class CapturedQuestion:
    snapshot_id: UUID
    source_question_id: UUID
    source_version: int
    source_hash: str
    payload: dict[str, Any]
    figures: tuple[CapturedFigure, ...]
