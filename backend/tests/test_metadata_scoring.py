"""难度八维计分：Decimal 精确、ROUND_HALF_UP、uncertain 与未校准约束。"""

from dataclasses import replace
from decimal import Decimal

import pytest

from app.services.metadata.catalog import load_rubric_seed
from app.services.metadata.scoring import (
    level_score,
    round_total,
    serialize_dimension_scores,
    summarize_scores,
)
from app.utils.errors import BusinessError


@pytest.fixture(scope="module")
def rubric():
    return load_rubric_seed()


def _levels(rubric, default="L0", **overrides):
    result = {}
    for dimension in rubric.dimensions:
        value = overrides.get(dimension.key, default)
        if value == "uncertain":
            result[dimension.key] = {"uncertain": True, "evidence_type": "derived"}
        else:
            result[dimension.key] = {"level": value, "evidence_type": "source", "evidence_ref": "s1"}
    return result


def test_seed_weights_sum_to_100(rubric):
    assert sum(d.max_score for d in rubric.dimensions) == Decimal(100)
    assert rubric.calibration_status == "uncalibrated"


def test_level_score_uses_exact_fractions():
    assert level_score(Decimal(15), "L1") == Decimal("3.75")
    assert level_score(Decimal(5), "L1") == Decimal("1.25")
    assert level_score(Decimal(10), "L4") == Decimal(10)
    with pytest.raises(BusinessError):
        level_score(Decimal(10), "L5")


def test_extremes(rubric):
    assert summarize_scores(rubric, _levels(rubric, "L0")).rounded_total == 0
    assert summarize_scores(rubric, _levels(rubric, "L4")).rounded_total == 100


def test_round_half_up_not_bankers(rubric):
    # 陷阱密度 L2 = 2.5，ROUND_HALF_UP 得 3（银行家舍入会得 2）。
    summary = summarize_scores(rubric, _levels(rubric, pitfall_density="L2"))
    assert summary.total_score == Decimal("2.5")
    assert summary.rounded_total == 3
    assert round_total(Decimal("0.5")) == 1


def test_rounding_only_at_end(rubric):
    # 3.75 + 1.25 = 5.00：逐项取整会得 4 + 1 = 5 以外的结果，这里必须精确为 5。
    summary = summarize_scores(
        rubric, _levels(rubric, knowledge_span="L1", pitfall_density="L1")
    )
    assert summary.total_score == Decimal("5.00")
    assert summary.rounded_total == 5


def test_uncertain_blocks_total_without_renormalization(rubric):
    summary = summarize_scores(rubric, _levels(rubric, "L4", case_analysis="uncertain"))
    assert summary.total_score is None
    assert summary.rounded_total is None
    assert summary.label is None
    assert summary.uncertain_dimensions == ("case_analysis",)
    scored = [d for d in summary.dimensions if not d.uncertain]
    assert len(scored) == len(rubric.dimensions) - 1


def test_uncertain_with_level_rejected(rubric):
    levels = _levels(rubric)
    levels["case_analysis"] = {"uncertain": True, "level": "L2"}
    with pytest.raises(BusinessError):
        summarize_scores(rubric, levels)


def test_missing_and_unknown_dimensions_rejected(rubric):
    levels = _levels(rubric)
    levels.pop("reasoning_depth")
    with pytest.raises(BusinessError):
        summarize_scores(rubric, levels)
    levels = _levels(rubric)
    levels["exam_position"] = {"level": "L2"}
    with pytest.raises(BusinessError):
        summarize_scores(rubric, levels)


def test_invalid_evidence_type_rejected(rubric):
    levels = _levels(rubric)
    levels["method_entry"]["evidence_type"] = "guess"
    with pytest.raises(BusinessError):
        summarize_scores(rubric, levels)


def test_uncalibrated_rubric_never_produces_label(rubric):
    mapping = [{"min_score": 0, "max_score": 100, "label": "中等"}]
    with pytest.raises(BusinessError):
        summarize_scores(rubric, _levels(rubric, "L2"), grade_mapping=mapping)
    summary = summarize_scores(rubric, _levels(rubric, "L2"))
    assert summary.rounded_total == 50
    assert summary.label is None
    assert summary.calibration_status == "uncalibrated"


def test_calibrated_mapping_requires_single_cover(rubric):
    calibrated = replace(rubric, calibration_status="calibrated")
    mapping = [
        {"min_score": 0, "max_score": 39, "label": "基础"},
        {"min_score": 40, "max_score": 69, "label": "中档"},
        {"min_score": 70, "max_score": 100, "label": "较难"},
    ]
    summary = summarize_scores(
        calibrated, _levels(rubric, "L2"), grade_mapping=mapping, grade_mapping_version="m1"
    )
    assert summary.label == "中档"
    assert summary.grade_mapping_version == "m1"
    overlapping = mapping + [{"min_score": 50, "max_score": 60, "label": "重叠"}]
    with pytest.raises(BusinessError):
        summarize_scores(calibrated, _levels(rubric, "L2"), grade_mapping=overlapping)
    gap = [mapping[0], mapping[2]]
    with pytest.raises(BusinessError):
        summarize_scores(calibrated, _levels(rubric, "L2"), grade_mapping=gap)


def test_serialization_uses_decimal_strings(rubric):
    summary = summarize_scores(rubric, _levels(rubric, knowledge_span="L1"))
    rows = serialize_dimension_scores(summary)
    first = next(row for row in rows if row["key"] == "knowledge_span")
    assert first["score"] == "3.75"
    assert first["max_score"] == "15"
