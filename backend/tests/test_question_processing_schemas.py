"""初加工严格输出合同：结构校验、目录/证据/步骤引用、缺失与不确定性。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md` 的
「数据与加工合同」与验收条件 2、3。这里只断言可观察的失败语义（错误码、
被拒事实、投影字段），不锁死内部实现细节。
"""

import json

import pytest

from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.snapshot import MetadataRunFailure
from app.services.question_processing.schemas import (
    FeatureCard,
    SolutionCard,
    allowed_source_refs,
    needs_review,
    validate_card,
)

CATALOG = {
    "kp:set": {"category": "knowledge", "name": "集合", "course_scope": "hs_required"},
    "kp:logic": {"category": "knowledge", "name": "常用逻辑用语", "course_scope": "hs_required"},
    "mth:enum": {"category": "method", "name": "列举法", "course_scope": "hs_required"},
}

SNAPSHOT = {
    "stem": "已知集合 A={1,2}，B={2,3}，求 A∩B。",
    "options_json": {"A": "{2}", "B": "{1,3}"},
    "answer_text": "A",
    "solution_text": "由交集定义直接列举公共元素。",
    "figures": [{"position": 1}],
}


def _card(**overrides):
    """构造一份合法特征卡；只覆盖调用方显式指定的字段。"""

    base = {
        "completeness": {
            "status": "analyzable",
            "reasons": [],
            "missing": [],
            "conflicts": [],
        },
        "meaning": {
            "objects": ["集合"],
            "representations": ["列举"],
            "variables": [],
            "quantifiers": [],
            "conditions": ["A={1,2}", "B={2,3}"],
            "goal": "求交集",
            "fixed_relations": ["A∩B⊆A"],
            "varying_relations": [],
        },
        "steps": [
            {
                "id": "step:1",
                "action": "列举 A 与 B 的公共元素",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": "source",
                "evidence_refs": ["solution"],
            }
        ],
        "turning_points": [],
        "final_answer": {"text": "{2}", "step_ids": ["step:1"]},
        "assessment_scope": "hs_required",
        "difficulty": {
            key: {
                "level": "L2",
                "uncertain": False,
                "evidence_type": "source",
                "evidence_ref": "stem",
                "note": "由题干条件评估",
            }
            for key in REQUIRED_DIMENSION_MAX_SCORES
        },
        "knowledge": [
            {"stable_id": "kp:set", "role": "core", "evidence_refs": ["stem"]}
        ],
        "methods": [{"stable_id": "mth:enum", "evidence_refs": ["solution"]}],
        "unmapped_concepts": [],
        "course_scope": {
            "applicable": ["hs_required"],
            "uncertain": False,
            "explanation": "属于必修课程范围。",
        },
        "uncertainties": [],
        "retrieval_summary": "已知两集合并求交集，用列举法找出公共元素。",
    }
    base.update(overrides)
    return base


def _validate(card, *, snapshot=None, catalog=None):
    return validate_card(
        json.dumps(card, ensure_ascii=False),
        catalog=CATALOG if catalog is None else catalog,
        snapshot=SNAPSHOT if snapshot is None else snapshot,
    )


def _rejected(card, *, snapshot=None, catalog=None):
    with pytest.raises(MetadataRunFailure) as excinfo:
        _validate(card, snapshot=snapshot, catalog=catalog)
    assert excinfo.value.error_code
    return excinfo.value


# --- 正常路径 ---------------------------------------------------------------


def test_valid_card_projects_catalog_names_not_model_supplied():
    result = _validate(_card())

    assert result["knowledge"][0]["name"] == "集合"
    assert result["knowledge"][0]["course_scope"] == "hs_required"
    assert result["methods"][0]["name"] == "列举法"
    assert result["input_missing_fields"] == []
    assert needs_review(result) is False


def test_evidence_refs_may_reference_figures_and_steps():
    card = _card(
        steps=[
            {
                "id": "step:1",
                "action": "读图定位",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": "source",
                "evidence_refs": ["figure:1"],
            },
            {
                "id": "step:2",
                "action": "由第一步推出结论",
                "depends_on": ["step:1"],
                "prerequisites": [],
                "evidence_type": "derived",
                "evidence_refs": ["step:1"],
            },
        ],
        turning_points=[
            {"description": "公共元素只有 2", "step_id": "step:2", "evidence_refs": ["solution"]}
        ],
    )

    result = _validate(card)

    assert [step["id"] for step in result["steps"]] == ["step:1", "step:2"]


# --- 严格 schema ------------------------------------------------------------


def test_extra_top_level_field_is_rejected():
    error = _rejected(_card(bogus=1))

    assert error.error_code == "processing_output_invalid"


def test_extra_nested_field_is_rejected():
    meaning = dict(_card()["meaning"], unexpected="x")

    error = _rejected(_card(meaning=meaning))

    assert error.error_code == "processing_output_invalid"


def test_wrong_scalar_type_is_rejected():
    meaning = dict(_card()["meaning"], objects=[1])

    error = _rejected(_card(meaning=meaning))

    assert error.error_code == "processing_output_invalid"


def test_empty_steps_is_rejected():
    error = _rejected(_card(steps=[]))

    assert error.error_code == "processing_output_invalid"


def test_invalid_role_and_evidence_type_are_rejected():
    bad_role = _rejected(
        _card(knowledge=[{"stable_id": "kp:set", "role": "primary", "evidence_refs": ["stem"]}])
    )
    bad_evidence = _rejected(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "a",
                    "depends_on": [],
                    "prerequisites": [],
                    "evidence_type": "guess",
                    "evidence_refs": ["stem"],
                }
            ]
        )
    )

    assert bad_role.error_code == "processing_output_invalid"
    assert bad_evidence.error_code == "processing_output_invalid"


def test_empty_retrieval_summary_is_rejected():
    """空摘要不得作为成功产物（验收条件 2）。"""

    error = _rejected(_card(retrieval_summary="   "))

    assert error.error_code == "processing_output_invalid"


def test_empty_text_entry_is_rejected():
    error = _rejected(_card(meaning=dict(_card()["meaning"], goal="")))

    assert error.error_code == "processing_output_invalid"


# --- 目录与稳定标识 ---------------------------------------------------------


def test_unknown_catalog_id_is_rejected():
    error = _rejected(
        _card(knowledge=[{"stable_id": "kp:invented", "role": "core", "evidence_refs": ["stem"]}])
    )

    assert error.error_code == "processing_output_invalid"


def test_category_mismatch_is_rejected():
    """知识 ID 不得冒充方法，反之亦然。"""

    error = _rejected(_card(methods=[{"stable_id": "kp:set", "evidence_refs": ["stem"]}]))

    assert error.error_code == "processing_output_invalid"


def test_duplicate_catalog_entries_are_rejected():
    error = _rejected(
        _card(
            knowledge=[
                {"stable_id": "kp:set", "role": "core", "evidence_refs": ["stem"]},
                {"stable_id": "kp:set", "role": "auxiliary", "evidence_refs": ["stem"]},
            ]
        )
    )

    assert error.error_code == "processing_output_invalid"


def test_empty_mapping_must_keep_unmapped_concepts():
    """知识映射为空时必须显式保留未匹配概念（验收条件 2、3）。"""

    error = _rejected(_card(knowledge=[]))

    assert error.error_code == "processing_output_invalid"

    kept = _validate(
        _card(
            knowledge=[],
            unmapped_concepts=[{"name": "超纲的抽象代数概念", "evidence_refs": ["stem"]}],
        )
    )
    assert kept["knowledge"] == []
    assert kept["unmapped_concepts"][0]["name"] == "超纲的抽象代数概念"
    assert needs_review(kept) is True


# --- 步骤图与证据引用 -------------------------------------------------------


def test_duplicate_step_id_is_rejected():
    step = _card()["steps"][0]
    error = _rejected(_card(steps=[step, dict(step, action="另一个动作")]))

    assert error.error_code


def test_step_dependency_cycle_is_rejected():
    error = _rejected(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "a",
                    "depends_on": ["step:2"],
                    "prerequisites": [],
                    "evidence_type": "source",
                    "evidence_refs": ["stem"],
                },
                {
                    "id": "step:2",
                    "action": "b",
                    "depends_on": ["step:1"],
                    "prerequisites": [],
                    "evidence_type": "source",
                    "evidence_refs": ["stem"],
                },
            ]
        )
    )

    assert error.error_code


def test_step_self_dependency_is_rejected():
    error = _rejected(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "a",
                    "depends_on": ["step:1"],
                    "prerequisites": [],
                    "evidence_type": "source",
                    "evidence_refs": ["stem"],
                }
            ]
        )
    )

    assert error.error_code


def test_dependency_on_unknown_step_is_rejected():
    error = _rejected(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "a",
                    "depends_on": ["step:9"],
                    "prerequisites": [],
                    "evidence_type": "source",
                    "evidence_refs": ["stem"],
                }
            ]
        )
    )

    assert error.error_code


def test_evidence_ref_to_missing_figure_is_rejected():
    """缺图时不得引用不存在的附图证据（验收条件 3）。"""

    error = _rejected(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "读图",
                    "depends_on": [],
                    "prerequisites": [],
                    "evidence_type": "source",
                    "evidence_refs": ["figure:7"],
                }
            ]
        ),
        snapshot={**SNAPSHOT, "figures": [{"position": 1}]},
    )

    assert error.error_code == "processing_output_invalid"


def test_evidence_ref_to_absent_answer_is_rejected():
    error = _rejected(
        _card(
            knowledge=[{"stable_id": "kp:set", "role": "core", "evidence_refs": ["answer"]}]
        ),
        snapshot={**SNAPSHOT, "answer_text": None},
    )

    assert error.error_code == "processing_output_invalid"


def test_turning_point_must_reference_existing_step():
    error = _rejected(
        _card(
            turning_points=[
                {"description": "关键转折", "step_id": "step:9", "evidence_refs": ["solution"]}
            ]
        )
    )

    assert error.error_code == "processing_output_invalid"


# --- 缺失与不确定性 ---------------------------------------------------------


def test_source_step_requires_source_evidence():
    error = _rejected(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "a",
                    "depends_on": [],
                    "prerequisites": [],
                    "evidence_type": "source",
                    "evidence_refs": ["step:1"],
                }
            ]
        )
    )

    assert error.error_code == "processing_output_invalid"


def test_missing_solution_forces_derived_steps():
    """缺原解析时解法步骤必须标为模型推导，不能冒充原文。"""

    error = _rejected(
        _card(),
        snapshot={**SNAPSHOT, "solution_text": None, "answer_text": None},
    )
    assert error.error_code == "processing_output_invalid"

    result = _validate(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "模型推导",
                    "depends_on": [],
                    "prerequisites": [],
                    "evidence_type": "derived",
                    "evidence_refs": ["stem"],
                }
            ],
            completeness={
                "status": "missing",
                "reasons": [],
                "missing": ["原解析缺失", "答案缺失"],
                "conflicts": [],
            },
            methods=[{"stable_id": "mth:enum", "evidence_refs": ["stem"]}],
        ),
        snapshot={**SNAPSHOT, "solution_text": None, "answer_text": None},
    )
    assert result["input_missing_fields"] == ["answer_text", "solution_text"]
    assert needs_review(result) is True


def test_missing_answer_or_solution_may_still_be_analyzable():
    """缺答案/解析但题面可独立求解时允许 analyzable；缺失仍进入 input_missing_fields。"""

    result = _validate(
        _card(
            steps=[
                {
                    "id": "step:1",
                    "action": "模型推导公共元素",
                    "depends_on": [],
                    "prerequisites": [],
                    "evidence_type": "derived",
                    "evidence_refs": ["stem"],
                }
            ],
            methods=[{"stable_id": "mth:enum", "evidence_refs": ["stem"]}],
        ),
        snapshot={**SNAPSHOT, "solution_text": None, "answer_text": None},
    )

    assert result["completeness"]["status"] == "analyzable"
    assert result["input_missing_fields"] == ["answer_text", "solution_text"]
    assert needs_review(result) is False


def test_missing_or_conflict_cannot_coexist_with_analyzable():
    error = _rejected(
        _card(
            completeness={
                "status": "analyzable",
                "reasons": [],
                "missing": ["附图缺失"],
                "conflicts": [],
            }
        )
    )

    assert error.error_code == "processing_output_invalid"


def test_non_analyzable_requires_explanation():
    error = _rejected(
        _card(completeness={"status": "needs_review", "reasons": [], "missing": [], "conflicts": []})
    )

    assert error.error_code == "processing_output_invalid"


def test_conflict_is_preserved_and_flagged():
    result = _validate(
        _card(
            completeness={
                "status": "needs_review",
                "reasons": [],
                "missing": [],
                "conflicts": ["答案与解析结论不一致"],
            }
        )
    )

    assert result["completeness"]["conflicts"] == ["答案与解析结论不一致"]
    assert needs_review(result) is True


@pytest.mark.parametrize(
    "override",
    [
        {"uncertainties": ["题意存在歧义"]},
        {"course_scope": {"applicable": ["hs_required"], "uncertain": True, "explanation": "范围不确定"}},
        {
            "completeness": {
                "status": "missing",
                "reasons": ["题干缺失关键条件"],
                "missing": [],
                "conflicts": [],
            }
        },
    ],
)
def test_uncertainty_surfaces_as_needs_review(override):
    result = _validate(_card(**override))

    assert needs_review(result) is True


def test_fully_determined_card_is_not_flagged_for_review():
    assert needs_review(_validate(_card())) is False


# --- v2：最终答案、评分范围与八维难度 -------------------------------------


def test_final_answer_must_reference_real_steps():
    error = _rejected(_card(final_answer={"text": "{2}", "step_ids": ["step:9"]}))

    assert error.error_code == "processing_output_invalid"
    assert error.message == "最终答案引用了不存在的解题步骤"


def test_final_answer_must_have_text_and_step_ids():
    empty_text = _rejected(_card(final_answer={"text": " ", "step_ids": ["step:1"]}))
    empty_steps = _rejected(_card(final_answer={"text": "{2}", "step_ids": []}))

    assert empty_text.error_code == "processing_output_invalid"
    assert empty_steps.error_code == "processing_output_invalid"


def test_missing_final_answer_requires_review_reason():
    error = _rejected(_card(final_answer=None))

    assert error.error_code == "processing_output_invalid"
    assert error.message == "无法得出答案时必须标明待复核并说明原因"

    accepted = _validate(
        _card(
            final_answer=None,
            completeness={
                "status": "missing",
                "reasons": ["无法确定最终答案"],
                "missing": [],
                "conflicts": [],
            },
            uncertainties=["无法确定最终答案"],
        )
    )
    assert accepted["final_answer"] is None
    assert needs_review(accepted) is True


def test_assessment_scope_must_match_course_scope():
    error = _rejected(_card(assessment_scope="hs_required_plus_selective"))

    assert error.error_code == "processing_output_invalid"
    assert error.message == "评分范围与课程适用范围不一致"

    accepted = _validate(
        _card(
            assessment_scope="hs_required_plus_selective",
            course_scope={
                "applicable": ["hs_required", "hs_required_plus_selective"],
                "uncertain": False,
                "explanation": "选择性必修也适用。",
            },
        )
    )
    assert accepted["assessment_scope"] == "hs_required_plus_selective"


def test_difficulty_requires_all_eight_dimensions():
    missing = dict(_card()["difficulty"])
    missing.pop("knowledge_span")
    error = _rejected(_card(difficulty=missing))

    extra = dict(
        _card()["difficulty"],
        invented={
            "level": "L2",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": "x",
        },
    )
    error_extra = _rejected(_card(difficulty=extra))

    assert error.error_code == "processing_output_invalid"
    assert error.message == "必须逐项评估完整的八个难度维度"
    assert error_extra.error_code == "processing_output_invalid"


def test_difficulty_uncertainty_must_match_null_level():
    uncertain_with_level = dict(_card()["difficulty"])
    uncertain_with_level["reasoning_depth"] = {
        "level": "L2",
        "uncertain": True,
        "evidence_type": "derived",
        "evidence_ref": "stem",
        "note": "x",
    }
    error = _rejected(_card(difficulty=uncertain_with_level))

    level_without_uncertain = dict(_card()["difficulty"])
    level_without_uncertain["reasoning_depth"] = {
        "level": None,
        "uncertain": False,
        "evidence_type": "derived",
        "evidence_ref": "stem",
        "note": "x",
    }
    error2 = _rejected(_card(difficulty=level_without_uncertain))

    assert error.error_code == "processing_output_invalid"
    assert "reasoning_depth" in error.message
    assert "等级与确定性不匹配" in error.message
    assert "uncertain=true" in error.message
    assert "level=L2" in error.message
    assert error.details["reason"] == "difficulty_level_uncertainty_mismatch"
    assert error.details["dimension"] == "reasoning_depth"
    assert error2.error_code == "processing_output_invalid"
    assert "reasoning_depth" in error2.message
    assert "等级与确定性不匹配" in error2.message
    assert "uncertain=false" in error2.message
    assert "level=null" in error2.message


def test_difficulty_source_evidence_must_come_from_original_input():
    bad = dict(_card()["difficulty"])
    bad["reasoning_depth"] = {
        "level": "L2",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "step:1",
        "note": "x",
    }
    error = _rejected(_card(difficulty=bad))

    assert error.error_code == "processing_output_invalid"
    assert error.message == "原文难度证据必须引用原始输入"
    assert error.details["dimension"] == "reasoning_depth"
    assert error.details["evidence_ref"] == "step:1"


def test_difficulty_evidence_ref_must_exist():
    bad = dict(_card()["difficulty"])
    bad["reasoning_depth"] = {
        "level": "L2",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "step:9",
        "note": "x",
    }
    error = _rejected(_card(difficulty=bad))

    assert error.error_code == "processing_output_invalid"
    assert "reasoning_depth" in error.message
    assert "证据引用不在允许范围" in error.message
    assert "step:9" in error.message
    assert error.details["reason"] == "difficulty_evidence_ref_invalid"
    assert error.details["dimension"] == "reasoning_depth"
    assert error.details["evidence_ref"] == "step:9"


def test_uncertain_difficulty_surfaces_as_needs_review():
    difficulty = dict(_card()["difficulty"])
    difficulty["reasoning_depth"] = {
        "level": None,
        "uncertain": True,
        "evidence_type": "derived",
        "evidence_ref": "stem",
        "note": "题干无法判断推理深度",
    }
    result = _validate(_card(difficulty=difficulty))

    assert result["difficulty"]["reasoning_depth"]["level"] is None
    assert needs_review(result) is True


def test_difficulty_evidence_type_must_be_source_or_derived():
    bad = dict(_card()["difficulty"])
    bad["reasoning_depth"] = {
        "level": "L2",
        "uncertain": False,
        "evidence_type": "guess",
        "evidence_ref": "stem",
        "note": "x",
    }
    error = _rejected(_card(difficulty=bad))

    assert error.error_code == "processing_output_invalid"


def test_allowed_source_refs_tracks_snapshot_fields_and_zero_based_figures():
    assert allowed_source_refs(SNAPSHOT) == ["stem", "options", "answer", "solution", "figure:1"]
    minimal_zero_based = {
        "stem_text": "如图，求角的大小。",
        "options_json": None,
        "answer_text": None,
        "solution_text": None,
        "figures": [{"position": 0}],
    }
    assert allowed_source_refs(minimal_zero_based) == ["stem", "figure:0"]
    assert allowed_source_refs({"stem_text": "纯题干", "figures": []}) == ["stem"]


def test_feature_card_json_schema_declares_difficulty_dimensions_and_field_rules():
    schema = FeatureCard.model_json_schema()
    difficulty_schema = schema["properties"]["difficulty"]
    assert difficulty_schema["required"] == list(REQUIRED_DIMENSION_MAX_SCORES)
    assert set(difficulty_schema["properties"]) == set(REQUIRED_DIMENSION_MAX_SCORES)
    assert difficulty_schema["additionalProperties"] is False

    rating_props = schema["$defs"]["DifficultyRating"]["properties"]
    assert rating_props["evidence_ref"]["minLength"] == 1
    assert "单个" in rating_props["evidence_ref"]["description"]
    assert "互斥" in rating_props["level"]["description"]
    assert "null" in rating_props["uncertain"]["description"]
    assert "source" in rating_props["evidence_type"]["description"]


def test_zero_based_figure_ref_accepted_and_fabricated_figure_one_rejected():
    zero_based_snapshot = {
        "stem_text": "如图，已知直线与圆相切，求半径。",
        "options_json": None,
        "answer_text": None,
        "solution_text": None,
        "figures": [{"position": 0}],
    }
    base_steps = [
        {
            "id": "step:1",
            "action": "读图并建立几何关系",
            "depends_on": [],
            "prerequisites": [],
            "evidence_type": "derived",
            "evidence_refs": ["stem", "figure:0"],
        }
    ]
    valid_difficulty = dict(_card()["difficulty"])
    valid_difficulty["representation_switch"] = {
        "level": "L2",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "figure:0",
        "note": "需结合附图转换表征",
    }
    accepted = _validate(
        _card(
            steps=base_steps,
            methods=[{"stable_id": "mth:enum", "evidence_refs": ["step:1"]}],
            difficulty=valid_difficulty,
        ),
        snapshot=zero_based_snapshot,
    )
    assert accepted["difficulty"]["representation_switch"]["evidence_ref"] == "figure:0"

    bad_difficulty = dict(valid_difficulty)
    bad_difficulty["representation_switch"] = {
        "level": "L2",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "figure:1",
        "note": "误写 1-based 附图引用",
    }
    error = _rejected(
        _card(
            steps=base_steps,
            methods=[{"stable_id": "mth:enum", "evidence_refs": ["step:1"]}],
            difficulty=bad_difficulty,
        ),
        snapshot=zero_based_snapshot,
    )
    assert error.error_code == "processing_output_invalid"
    assert "representation_switch" in error.message
    assert "figure:1" in error.message
    assert "figure:0" in error.message
    assert error.details["allowed_source_refs"] == ["stem", "figure:0"]


def test_difficulty_evidence_ref_rejects_empty_comma_joined_and_absent_fields():
    empty_diff = dict(_card()["difficulty"])
    empty_diff["computation_load"] = {
        "level": "L1",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "",
        "note": "空引用",
    }
    empty_err = _rejected(_card(difficulty=empty_diff))
    assert empty_err.error_code == "processing_output_invalid"
    assert empty_err.details["reason"] == "schema_validation_failed"
    assert any(
        issue["loc"] == "difficulty.computation_load.evidence_ref"
        for issue in empty_err.details["issues"]
    )

    joined_diff = dict(_card()["difficulty"])
    joined_diff["condition_transform"] = {
        "level": "L2",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "stem,figure:1",
        "note": "逗号拼接多个引用",
    }
    joined_err = _rejected(_card(difficulty=joined_diff))
    assert joined_err.error_code == "processing_output_invalid"
    assert "condition_transform" in joined_err.message
    assert "stem,figure:1" in joined_err.message
    assert joined_err.details["reason"] == "difficulty_evidence_ref_invalid"

    no_solution_snapshot = {**SNAPSHOT, "answer_text": None, "solution_text": None}
    derived_steps = [
        {
            "id": "step:1",
            "action": "由题干推导",
            "depends_on": [],
            "prerequisites": [],
            "evidence_type": "derived",
            "evidence_refs": ["stem"],
        }
    ]
    for absent_ref in ("solution", "answer"):
        absent_diff = dict(_card()["difficulty"])
        absent_diff["method_entry"] = {
            "level": "L2",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": absent_ref,
            "note": "引用不存在字段",
        }
        absent_err = _rejected(
            _card(
                steps=derived_steps,
                methods=[{"stable_id": "mth:enum", "evidence_refs": ["stem"]}],
                difficulty=absent_diff,
            ),
            snapshot=no_solution_snapshot,
        )
        assert absent_err.error_code == "processing_output_invalid"
        assert "method_entry" in absent_err.message
        assert absent_ref in absent_err.message
        assert absent_err.details["reason"] == "difficulty_evidence_ref_invalid"


def test_difficulty_mismatch_and_invalid_ref_errors_are_distinguishable():
    mismatch_diff = dict(_card()["difficulty"])
    mismatch_diff["case_analysis"] = {
        "level": "L1",
        "uncertain": True,
        "evidence_type": "source",
        "evidence_ref": "stem",
        "note": "不匹配",
    }
    ref_diff = dict(_card()["difficulty"])
    ref_diff["pitfall_density"] = {
        "level": "L1",
        "uncertain": False,
        "evidence_type": "source",
        "evidence_ref": "figure:99",
        "note": "不存在的图",
    }

    mismatch_err = _rejected(_card(difficulty=mismatch_diff))
    ref_err = _rejected(_card(difficulty=ref_diff))

    assert mismatch_err.message != ref_err.message
    assert mismatch_err.details["reason"] != ref_err.details["reason"]
    assert "case_analysis" in mismatch_err.message
    assert "等级与确定性不匹配" in mismatch_err.message
    assert "pitfall_density" in ref_err.message
    assert "证据引用不在允许范围" in ref_err.message


SOLUTION_FIELDS = (
    "completeness",
    "meaning",
    "steps",
    "turning_points",
    "final_answer",
    "uncertainties",
    "retrieval_summary",
)
TEACHING_ATTRIBUTES = (
    "assessment_scope",
    "difficulty",
    "knowledge",
    "methods",
    "unmapped_concepts",
    "course_scope",
)


def _solution_card(**overrides):
    base = {key: _card()[key] for key in SOLUTION_FIELDS}
    base.update(overrides)
    return base


def _validate_solution(card, *, snapshot=None):
    return validate_card(
        json.dumps(card, ensure_ascii=False),
        catalog=None,
        snapshot=SNAPSHOT if snapshot is None else snapshot,
        mode="solution",
    )


def _rejected_solution(card, *, snapshot=None):
    with pytest.raises(MetadataRunFailure) as excinfo:
        _validate_solution(card, snapshot=snapshot)
    assert excinfo.value.error_code == "processing_output_invalid"
    return excinfo.value


# --- 解答模式：只输出解答投影，不产出教学属性 -------------------------------


def test_solution_schema_has_exactly_the_seven_solution_fields():
    properties = SolutionCard.model_json_schema()["properties"]

    assert set(properties) == set(SOLUTION_FIELDS)
    for key in TEACHING_ATTRIBUTES:
        assert key not in properties


def test_solution_validation_projects_only_solution_fields():
    result = _validate_solution(_solution_card())

    assert set(result) == set(SOLUTION_FIELDS) | {"input_missing_fields"}
    assert result["input_missing_fields"] == []
    for key in TEACHING_ATTRIBUTES:
        assert key not in result


def test_solution_validation_rejects_teaching_attributes():
    values = {
        "assessment_scope": "hs_required",
        "difficulty": _card()["difficulty"],
        "knowledge": [],
        "methods": [],
        "unmapped_concepts": [],
        "course_scope": _card()["course_scope"],
    }
    for key in TEACHING_ATTRIBUTES:
        error = _rejected_solution(_solution_card(**{key: values[key]}))
        assert "不符合题意、解法和答案结构要求" in error.message
        assert key in error.message or key in json.dumps(error.details, ensure_ascii=False)


def test_solution_validation_reports_missing_answer_and_solution_inputs():
    card = _solution_card(
        steps=[
            {
                "id": "step:1",
                "action": "模型推导公共元素",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": "derived",
                "evidence_refs": ["stem"],
            }
        ]
    )
    result = _validate_solution(
        card,
        snapshot={**SNAPSHOT, "answer_text": None, "solution_text": None},
    )

    assert result["completeness"]["status"] == "analyzable"
    assert result["input_missing_fields"] == ["answer_text", "solution_text"]


def test_solution_validation_requires_derived_step_without_solution():
    card = _solution_card(
        steps=[
            {
                "id": "step:1",
                "action": "引用题干的原文步骤",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": "source",
                "evidence_refs": ["stem"],
            }
        ]
    )
    error = _rejected_solution(card, snapshot={**SNAPSHOT, "solution_text": None})

    assert "缺少原解析时解法步骤必须标为模型推导" in error.message


def test_solution_validation_rejects_invalid_evidence_and_step_references():
    bad_evidence = _solution_card(
        steps=[
            {
                "id": "step:1",
                "action": "引用不存在的图",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": "source",
                "evidence_refs": ["figure:9"],
            }
        ]
    )
    bad_answer_ref = _solution_card(final_answer={"text": "{2}", "step_ids": ["step:9"]})
    bad_completeness = _solution_card(
        completeness={
            "status": "analyzable",
            "reasons": [],
            "missing": ["原解析缺失"],
            "conflicts": [],
        }
    )

    for card in (bad_evidence, bad_answer_ref, bad_completeness):
        error = _rejected_solution(card)
        assert error.error_code == "processing_output_invalid"
