"""模块职责：后端自动化测试（backend/tests/test_quality_router.py）。"""

from decimal import Decimal
import uuid

import pytest

from app.models import QuestionCandidate, ReviewPolicy
from app.services.questions.quality_router import ReviewPolicySnapshot, route_quality


@pytest.fixture
def policy():
    """构造固定版本与阈值的评审策略对象。"""
    return ReviewPolicySnapshot(
        version=7,
        auto_approve_enabled=True,
        auto_approve_min_confidence=Decimal("0.9500"),
        provisional_min_confidence=Decimal("0.8000"),
        random_sample_rate=Decimal("0"),
    )


def _candidate(**overrides):
    values = {
        "id": uuid.UUID(int=1),
        "hard_gate_failed": False,
        "confidence": Decimal("0.9600"),
        "answer_text": None,
        "solution_text": None,
    }
    values.update(overrides)
    return QuestionCandidate(**values)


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


def test_missing_confidence_requires_review(policy):
    result = route_quality(_candidate(confidence=None), policy)

    assert result.kind == "review_required"
    assert result.reason == "confidence_unavailable"


def test_freeze_preserves_current_duplicate_policy(policy):
    row = ReviewPolicy(
        version=policy.version,
        auto_approve_enabled=policy.auto_approve_enabled,
        auto_approve_min_confidence=policy.auto_approve_min_confidence,
        provisional_min_confidence=policy.provisional_min_confidence,
        random_sample_rate=policy.random_sample_rate,
        duplicate_detection_enabled=False,
        similar_candidate_threshold=Decimal("0.91"),
        auto_duplicate_threshold=Decimal("0.97"),
    )

    snapshot = ReviewPolicySnapshot.from_state(ReviewPolicySnapshot.from_policy(row).to_state())

    assert snapshot.duplicate_detection_enabled is False
    assert snapshot.similar_candidate_threshold == Decimal("0.91")
    assert snapshot.auto_duplicate_threshold == Decimal("0.97")


def test_historical_snapshot_can_omit_duplicate_policy():
    snapshot = ReviewPolicySnapshot.from_state({
        "version": 7,
        "auto_approve_enabled": True,
        "auto_approve_min_confidence": "0.95",
        "provisional_min_confidence": "0.80",
        "random_sample_rate": "0",
    })

    assert snapshot.duplicate_detection_enabled is True
    assert snapshot.similar_candidate_threshold == Decimal("0.92")
    assert snapshot.auto_duplicate_threshold == Decimal("0.98")
