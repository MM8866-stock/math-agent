from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.questions.quality_router import route_quality


@pytest.fixture
def policy():
    return SimpleNamespace(
        version=7,
        auto_approve_enabled=True,
        auto_approve_min_confidence=Decimal("0.9500"),
        provisional_min_confidence=Decimal("0.8000"),
        random_sample_rate=Decimal("0"),
    )


def _candidate(**overrides):
    values = {
        "hard_gate_failed": False,
        "confidence": Decimal("0.9600"),
        "question_type": "choice",
        "options_json": ["A. 1", "B. 2"],
        "answer_text": None,
        "solution_text": None,
        "difficulty_score": None,
        "knowledge_points": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def test_hard_gate_always_requires_review(policy):
    result = route_quality(_candidate(hard_gate_failed=True), policy)

    assert result.kind == "review_required"
    assert result.reason == "hard_gate_failed"
    assert result.review_policy_version == 7


def test_high_confidence_candidate_is_auto_approved(policy):
    result = route_quality(_candidate(), policy)

    assert result.kind == "active"
    assert result.review_policy_version == 7


def test_mid_confidence_candidate_is_provisional(policy):
    result = route_quality(_candidate(confidence=Decimal("0.8000")), policy)

    assert result.kind == "provisional"


def test_missing_answer_solution_difficulty_and_knowledge_do_not_downgrade(policy):
    result = route_quality(_candidate(), policy)

    assert result.kind == "active"
