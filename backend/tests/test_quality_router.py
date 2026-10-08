"""模块职责：后端自动化测试（backend/tests/test_quality_router.py）。"""

from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.questions.quality_router import route_quality


@pytest.fixture
def policy():
    """构造固定版本与阈值的评审策略对象。"""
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
    """校验硬门禁失败一律进入人工复核并记录策略版本。"""
    result = route_quality(_candidate(hard_gate_failed=True), policy)

    assert result.kind == "review_required"
    assert result.reason == "hard_gate_failed"
    assert result.review_policy_version == 7


def test_high_confidence_candidate_is_auto_approved(policy):
    """校验高置信度候选自动通过并记录策略版本。"""
    result = route_quality(_candidate(), policy)

    assert result.kind == "active"
    assert result.review_policy_version == 7


def test_mid_confidence_candidate_is_provisional(policy):
    """校验中等置信度候选进入暂定状态。"""
    result = route_quality(_candidate(confidence=Decimal("0.8000")), policy)

    assert result.kind == "provisional"


def test_missing_answer_solution_difficulty_and_knowledge_do_not_downgrade(policy):
    """校验缺少答案/解析/难度/知识点不会降级判定。"""
    result = route_quality(_candidate(), policy)

    assert result.kind == "active"
    assert result.review_policy_version == 7
