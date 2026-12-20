"""条件式组卷的纯类型，不依赖请求模型、数据库或模型服务。"""

from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

ComposerSubject = Literal["math", "english", "physics"]
ShanghaiRolloutSubject = Literal["english", "physics"]
EnglishGrade = Literal["高一", "高二", "高三"]
QuestionKind = Literal["choice", "fill_blank", "subjective", "proof"]
ResultStatus = Literal["complete", "partial", "empty"]
EstimatedDifficulty = Literal["estimated_easy", "estimated_medium", "estimated_hard"]
DifficultyOption = Literal["any", "estimated_easy", "estimated_medium", "estimated_hard"]

COMPOSER_SUBJECTS: tuple[ComposerSubject, ...] = ("math", "english", "physics")
SHANGHAI_ROLLOUT_COMPOSER_SUBJECTS: tuple[ShanghaiRolloutSubject, ...] = ("english", "physics")
ENGLISH_GRADES: tuple[EnglishGrade, ...] = ("高一", "高二", "高三")

DIFFICULTY_OPTIONS: tuple[DifficultyOption, ...] = (
    "any", "estimated_easy", "estimated_medium", "estimated_hard",
)

QUESTION_KINDS: tuple[QuestionKind, ...] = (
    "choice",
    "fill_blank",
    "subjective",
    "proof",
)

ENGLISH_QUESTION_KINDS: tuple[QuestionKind, ...] = (
    "choice",
    "fill_blank",
    "subjective",
)


@dataclass(frozen=True)
class Candidate:
    question_id: UUID
    question_type: QuestionKind
    content_fingerprint: str | None


@dataclass(frozen=True)
class CountRow:
    requested: int
    available: int
    actual: int
    shortfall: int


@dataclass(frozen=True)
class Selection:
    question_ids: tuple[UUID, ...]
    counts: dict[QuestionKind, CountRow]
    result_status: ResultStatus


@dataclass(frozen=True)
class CandidatePool:
    candidates: tuple[Candidate, ...]
    expanded_scope: dict[str, Any]
    matching_basis_by_question: dict[UUID, dict[str, Any]]
    diagnostics: dict[str, int]
