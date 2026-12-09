"""结构化确认候选题与正式题的重复关系。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping
import uuid

from app.services.questions.normalization import normalize_question
from app.services.questions.quality_router import ReviewPolicySnapshot

SIMILAR_THRESHOLD = 0.92
AUTO_DUPLICATE_THRESHOLD = 0.98


@dataclass(frozen=True)
class DuplicateMatch:
    """一条相似题目匹配结果：题目 ID、相似度与题目对象。"""
    question_id: uuid.UUID
    score: float
    question: object


@dataclass(frozen=True)
class DuplicateDecision:
    """重复判定结论：类型、原因、关联题目与证据。"""
    kind: str
    reason: str | None = None
    question_id: uuid.UUID | None = None
    evidence: dict[str, object] | None = None


def classify_similarity(score: float) -> str:
    """按相似度阈值把匹配结果分为新题、相似或高度重复。"""
    if score < SIMILAR_THRESHOLD:
        return "new"
    if score < AUTO_DUPLICATE_THRESHOLD:
        return "similar"
    return "high"


def decide_duplicate(
    candidate: object,
    matches: Iterable[object],
    *,
    policy: ReviewPolicySnapshot | None = None,
) -> DuplicateDecision:
    """Apply frozen similarity bands, then require one full structural match."""
    if policy is not None and not policy.duplicate_detection_enabled:
        return DuplicateDecision(kind="new")
    similar = float(policy.similar_candidate_threshold) if policy is not None else SIMILAR_THRESHOLD
    automatic = float(policy.auto_duplicate_threshold) if policy is not None else AUTO_DUPLICATE_THRESHOLD
    high_matches = [match for match in matches if _score(match) >= automatic]
    similar_matches = [match for match in matches if similar <= _score(match) < automatic]
    if not high_matches:
        return DuplicateDecision(
            kind="similar" if similar_matches else "new",
            evidence={"similar_matches": [_evidence(match) for match in similar_matches]} if similar_matches else None,
        )

    comparisons = [(_target(match), match, _structure(candidate, _target(match))) for match in high_matches]
    high_evidence = {"high_matches": [_evidence(match) for match in high_matches]}
    if any(_known_answers_conflict(candidate, target) for target, _, _ in comparisons):
        return DuplicateDecision(
            kind="must_review",
            reason="known_answer_conflict",
            evidence=high_evidence,
        )
    if any(not all(comparison.values()) for _, _, comparison in comparisons):
        return DuplicateDecision(
            kind="must_review",
            reason="structural_conflict",
            evidence=high_evidence,
        )
    if len(comparisons) != 1:
        return DuplicateDecision(
            kind="must_review",
            reason="multiple_structural_targets",
            evidence=high_evidence,
        )

    target, match, comparison = comparisons[0]
    answer_state = "consistent" if _has_answer(candidate) and _has_answer(target) else "unknown"
    return DuplicateDecision(
        kind="duplicate",
        question_id=_question_id(match, target),
        evidence={
            "similarity": _score(match),
            "structural_match": comparison,
            "answer": answer_state,
        },
    )


def _structure(left: object, right: object) -> dict[str, bool]:
    left_normalized = normalize_question(_content(left))
    right_normalized = normalize_question(_content(right))
    return {
        "question_type": left_normalized.question_type == right_normalized.question_type,
        "stem": left_normalized.stem == right_normalized.stem,
        "options": left_normalized.options == right_normalized.options,
        "formulas": left_normalized.formulas == right_normalized.formulas,
    }


def _content(value: object) -> dict[str, object]:
    return {
        "question_type": _value(value, "question_type"),
        "stem_text": _value(value, "stem_text"),
        "options_json": _value(value, "options_json"),
        "formulas": _value(value, "formulas"),
    }


def _target(match: object) -> object:
    return _value(match, "question") or _value(match, "target") or match


def _question_id(match: object, target: object) -> uuid.UUID:
    value = _value(match, "question_id") or _value(target, "id")
    if not isinstance(value, uuid.UUID):
        raise ValueError("duplicate match has no question id")
    return value


def _score(match: object) -> float:
    raw = _value(match, "score")
    if raw is None:
        raw = 1 - float(_value(match, "distance"))
    return float(raw)


def _evidence(match: object) -> dict[str, object]:
    return {"question_id": str(_question_id(match, _target(match))), "similarity": _score(match)}


def _known_answers_conflict(left: object, right: object) -> bool:
    return _has_answer(left) and _has_answer(right) and _answer(left) != _answer(right)


def _has_answer(value: object) -> bool:
    return bool(_answer(value))


def _answer(value: object) -> str:
    return str(_value(value, "answer_text") or "").strip()


def _value(value: object, key: str) -> Any:
    if isinstance(value, Mapping):
        return value.get(key)
    return getattr(value, key, None)
