"""根据冻结的审核策略为新候选题选择质量路径。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import hashlib
from typing import Mapping, cast

from app.models.question_candidate import QuestionCandidate
from app.models.review_policy import ReviewPolicy


@dataclass(frozen=True)
class ReviewPolicySnapshot:
    """冻结的审核策略：版本、自动批准阈值、重复判定开关与抽样比例。"""
    version: int
    auto_approve_enabled: bool
    auto_approve_min_confidence: Decimal
    provisional_min_confidence: Decimal
    random_sample_rate: Decimal
    duplicate_detection_enabled: bool = True
    similar_candidate_threshold: Decimal = Decimal("0.92")
    auto_duplicate_threshold: Decimal = Decimal("0.98")

    @classmethod
    def from_policy(cls, policy: ReviewPolicy) -> "ReviewPolicySnapshot":
        """由审核策略记录构造快照。"""
        return cls(
            version=policy.version,
            auto_approve_enabled=policy.auto_approve_enabled,
            auto_approve_min_confidence=policy.auto_approve_min_confidence,
            provisional_min_confidence=policy.provisional_min_confidence,
            random_sample_rate=policy.random_sample_rate,
            duplicate_detection_enabled=policy.duplicate_detection_enabled,
            similar_candidate_threshold=policy.similar_candidate_threshold,
            auto_duplicate_threshold=policy.auto_duplicate_threshold,
        )

    @classmethod
    def from_state(cls, value: Mapping[str, object]) -> "ReviewPolicySnapshot":
        """由状态字典还原审核策略快照。"""
        return cls(
            version=int(cast(int | float | str, value["version"])),
            auto_approve_enabled=bool(value["auto_approve_enabled"]),
            auto_approve_min_confidence=Decimal(str(value["auto_approve_min_confidence"])),
            provisional_min_confidence=Decimal(str(value["provisional_min_confidence"])),
            random_sample_rate=Decimal(str(value["random_sample_rate"])),
            duplicate_detection_enabled=bool(value.get("duplicate_detection_enabled", True)),
            similar_candidate_threshold=Decimal(str(value.get("similar_candidate_threshold", "0.92"))),
            auto_duplicate_threshold=Decimal(str(value.get("auto_duplicate_threshold", "0.98"))),
        )

    def to_state(self) -> dict[str, object]:
        """把快照序列化为状态字典（Decimal 转字符串）。"""
        return {key: str(value) if isinstance(value, Decimal) else value for key, value in self.__dict__.items()}


@dataclass(frozen=True)
class QualityDecision:
    """质量路由结论：路径类型、原因与所用策略版本。"""
    kind: str
    reason: str
    review_policy_version: int


def route_quality(candidate: QuestionCandidate, snapshot: ReviewPolicySnapshot) -> QualityDecision:
    """按冻结策略与候选置信度决定自动批准、暂定还是转人工审核。"""
    if candidate.hard_gate_failed:
        return QualityDecision("review_required", "hard_gate_failed", snapshot.version)
    confidence = candidate.confidence
    if confidence is None:
        return QualityDecision("review_required", "confidence_unavailable", snapshot.version)
    if confidence < snapshot.provisional_min_confidence:
        return QualityDecision("review_required", "confidence_below_provisional", snapshot.version)
    if (
        snapshot.auto_approve_enabled
        and confidence >= snapshot.auto_approve_min_confidence
        and not is_sampled(candidate, snapshot.random_sample_rate)
    ):
        return QualityDecision("active", "auto_approved", snapshot.version)
    return QualityDecision("provisional", "provisional_review", snapshot.version)


def is_sampled(candidate: QuestionCandidate, rate: Decimal) -> bool:
    """按候选 ID 确定性抽样：同一题永远得到同一结论，重复分流不会改变抽中名单。"""
    if rate <= 0:
        return False
    if rate >= 1:
        return True
    digest = hashlib.sha256(str(candidate.id).encode()).digest()
    return Decimal(int.from_bytes(digest[:8], "big")) / Decimal(2**64) < rate
