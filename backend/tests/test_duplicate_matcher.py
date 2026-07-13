from types import SimpleNamespace
import uuid

import pytest

from app.services.questions.duplicate_matcher import (
    classify_similarity,
    decide_duplicate,
)


def _candidate(**overrides):
    values = {
        "id": uuid.uuid4(),
        "question_type": "choice",
        "stem_text": " 求 x 的值 ",
        "options_json": ["A. 1", "B. 2"],
        "formulas": ["x+1"],
        "answer_text": "A",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _match(score: float, **overrides):
    values = {
        "question_id": uuid.uuid4(),
        "score": score,
        "question_type": "choice",
        "stem_text": "求 x 的值",
        "options_json": ["A. 1", "B. 2"],
        "formulas": ["x+1"],
        "answer_text": "A",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


@pytest.mark.parametrize(
    ("score", "expected"),
    [(0.9199, "new"), (0.92, "similar"), (0.9799, "similar")],
)
def test_similarity_bands(score, expected):
    assert classify_similarity(score) == expected


def test_high_score_with_answer_conflict_never_auto_merges():
    target = _match(0.999, answer_text="B")
    result = decide_duplicate(
        _candidate(answer_text="A"),
        [target],
    )

    assert result.kind == "must_review"
    assert result.reason == "known_answer_conflict"
    assert result.evidence == {
        "high_matches": [{"question_id": str(target.question_id), "similarity": 0.999}]
    }


def test_multiple_exact_targets_never_choose_arbitrarily():
    result = decide_duplicate(_candidate(), [_match(0.999), _match(0.998)])

    assert result.kind == "must_review"
    assert result.reason == "multiple_structural_targets"


def test_high_score_requires_all_structural_fields_to_match():
    result = decide_duplicate(
        _candidate(),
        [_match(0.999, options_json=["B. 2", "A. 1"])],
    )

    assert result.kind == "must_review"
    assert result.reason == "structural_conflict"


def test_exactly_one_structural_target_is_duplicate_and_keeps_evidence():
    target = _match(0.999)

    result = decide_duplicate(_candidate(), [target])

    assert result.kind == "duplicate"
    assert result.question_id == target.question_id
    assert result.evidence == {
        "similarity": 0.999,
        "structural_match": {
            "question_type": True,
            "stem": True,
            "options": True,
            "formulas": True,
        },
        "answer": "consistent",
    }
