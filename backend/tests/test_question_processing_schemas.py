"""初加工严格输出合同：结构校验、目录/证据/步骤引用、缺失与不确定性。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md` 的
「数据与加工合同」与验收条件 2、3。这里只断言可观察的失败语义（错误码、
被拒事实、投影字段），不锁死内部实现细节。
"""

import json

import pytest

from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.snapshot import MetadataRunFailure
from app.services.question_processing.schemas import needs_review, validate_card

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
    assert error.message == "难度等级、确定性或证据引用无效"
    assert error2.error_code == "processing_output_invalid"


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
    assert error.message == "难度等级、确定性或证据引用无效"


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
