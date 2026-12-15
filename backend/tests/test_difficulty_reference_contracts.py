"""难度参考批次 Task 1 的纯函数契约验收。

覆盖：盲审白名单投影（嵌套来源/模型字段不泄漏、纯图选项与图 A/B 归属保留）、
创建/标注输入严格性（未知字段、布尔版本、reason 600 边界）、人工标签处置矩阵、
确定性抽样（固定去重代表、22/20 与 1/20 计数、种子与目标量校验）以及覆盖汇总计数。

不连接数据库、不调用模型、不读写真实图片；输入只来自
``tests/difficulty_reference_support.py`` 的哨兵 payload。
"""

from __future__ import annotations

import copy
import json
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.schemas.difficulty_reference import (
    COVERAGE_AXES,
    BlindEntryView,
    BlindOption,
    BlindQuestion,
    CountFields,
    CoverageSummary,
    CreateReferenceInput,
    CreateReferenceResult,
    LabelInput,
    LabelResult,
    LabelView,
    ReferenceList,
    ReferenceSummary,
    ReferenceView,
    ReviewProgress,
)
from app.services.difficulty_calibration.projection import project_blind_question
from app.services.difficulty_calibration.sampling import (
    deduplicate_reference_candidates,
    label_disposition,
    select_reference_candidates,
    summarize_coverage,
)
from app.services.difficulty_calibration.types import CoverageCandidate
from app.utils.errors import BusinessError, ErrorCode
from tests.difficulty_reference_support import source_payload

SEED = "a" * 64
CONTENT_HASH = "b" * 64
REQUEST_KEY = "00000000-0000-0000-0000-0000000000a1"
ENTRY_ID = "00000000-0000-0000-0000-0000000000b1"
FIGURE_STEM_ID = "00000000-0000-0000-0000-0000000000f0"
FIGURE_OPTION_ID = "00000000-0000-0000-0000-0000000000f1"
QUESTION_TYPES = ("choice", "fill_blank", "subjective", "proof")


def _candidate(
    question_id: int,
    question_type: str,
    fingerprint: str | None,
    **strata: tuple[str, ...],
) -> CoverageCandidate:
    """构造固定候选；未给出的轴由采样实现按 unknown 处理。"""

    return CoverageCandidate(
        UUID(int=question_id), question_type, fingerprint, dict(strata)
    )


def _pool(size: int) -> list[CoverageCandidate]:
    """生成 size 个指纹唯一、题型轮转且知识层可覆盖的候选。"""

    return [
        _candidate(
            index,
            QUESTION_TYPES[index % len(QUESTION_TYPES)],
            f"fingerprint-{index}",
            knowledge=(f"k{index % 3}",),
        )
        for index in range(1, size + 1)
    ]


def _coverage_rows(
    *,
    available_count: int = 22,
    actual_count: int = 20,
) -> list[CoverageSummary]:
    """按固定六轴顺序构造可通过自身一致性校验的覆盖行。"""

    assert actual_count <= available_count
    return [
        CoverageSummary(
            axis=axis,
            candidate_strata_count=1,
            covered_strata_count=1,
            uncovered_strata_count=0,
            unknown_candidate_count=0,
            unknown_sample_count=0,
        )
        for axis in COVERAGE_AXES
    ]


def _reference_summary(
    *,
    available_count: int = 22,
    actual_count: int = 20,
    shortfall_count: int | None = None,
) -> ReferenceSummary:
    """构造与计数自洽的参考集摘要。"""

    return ReferenceSummary(
        id=UUID(int=100),
        course_scope="hs_required",
        purpose="development",
        sampling_version="reference-v1",
        content_hash=CONTENT_HASH,
        requested_count=20,
        available_count=available_count,
        actual_count=actual_count,
        shortfall_count=(
            20 - actual_count if shortfall_count is None else shortfall_count
        ),
        created_at="2026-11-13T00:00:00Z",
        coverage=_coverage_rows(
            available_count=available_count, actual_count=actual_count
        ),
    )


def _label_input(**overrides: object) -> dict[str, object]:
    """标注输入的合法基线；用例只覆盖需要变化的字段。"""

    data: dict[str, object] = {
        "request_key": REQUEST_KEY,
        "entry_id": ENTRY_ID,
        "content_hash": CONTENT_HASH,
        "expected_version": 0,
        "grade": "medium",
        "reason": "",
        "contaminated": False,
        "content_error": False,
        "solution_conflict": False,
    }
    data.update(overrides)
    return data


# ---------------------------------------------------------------------------
# 1.1 盲审投影：白名单、纯图选项与私有字段隔离
# ---------------------------------------------------------------------------


def test_blind_projection_keeps_pure_image_and_drops_nested_private_fields() -> None:
    payload = source_payload()
    before = json.dumps(payload, ensure_ascii=False, sort_keys=True)

    body = project_blind_question(payload, course_scope="hs_required").model_dump(
        mode="json"
    )

    assert set(body) == {
        "question_type",
        "course_scope",
        "stem_text",
        "options",
        "answer_text",
        "analysis_text",
        "solution_text",
        "key_point_text",
        "notes_text",
        "formulas",
        "figures",
    }
    assert body["options"] == [{"label": "A", "text": ""}]
    assert body["formulas"] == ["x^2"]
    assert body["figures"][0]["path"] == "题图 1"
    assert body["figures"][0]["option_label"] is None
    assert body["figures"][0]["artifact_id"] == FIGURE_STEM_ID
    assert body["figures"][1]["path"] == "题图 2"
    assert body["figures"][1]["option_label"] == "A"
    assert body["figures"][1]["artifact_id"] == FIGURE_OPTION_ID
    assert body["stem_text"] is None
    assert len(body["figures"]) == 2
    assert body["answer_text"] == "A"
    assert body["solution_text"] == "由图可知。"
    assert body["question_type"] == "choice"
    assert body["course_scope"] == "hs_required"

    serialized = json.dumps(body, ensure_ascii=False)
    assert "LEAK_" not in serialized
    assert "difficulty_score" not in serialized
    assert "/secret" not in serialized
    for private_key in (
        "metadata",
        "sources",
        "content_provenance",
        "matching_basis",
        "paper_title",
        "source_url",
        "model",
    ):
        assert private_key not in serialized

    # 投影只读不写：完整 payload 原样保留。
    assert json.dumps(payload, ensure_ascii=False, sort_keys=True) == before


def test_projection_rejects_empty_option_without_bound_figure() -> None:
    payload = source_payload()
    # 去掉唯一绑定 A 的图，A 仍是空文本 → 纯图选项失去图归属，整题拒绝。
    payload["figures"] = [payload["figures"][0]]

    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(payload, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE


def test_projection_rejects_option_figure_bound_to_missing_option() -> None:
    payload = source_payload()
    payload["figures"][1]["option_label"] = "B"

    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(payload, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE


def test_projection_allows_null_role_unbound_figure_only_with_readable_stem() -> None:
    payload = source_payload()
    payload["stem_text"] = "已知函数 f(x)。"
    payload["options_json"] = {"options": [{"label": "A", "text": "1"}]}
    payload["figures"] = [
        {
            "artifact_id": FIGURE_STEM_ID,
            "path": "/secret/LEAK_UNBOUND.png",
            "role": None,
            "option_label": None,
        }
    ]

    body = project_blind_question(payload, course_scope="hs_required").model_dump(
        mode="json"
    )
    assert body["figures"][0]["path"] == "题图 1"
    assert body["figures"][0]["role"] is None
    assert body["figures"][0]["option_label"] is None
    assert "/secret" not in json.dumps(body, ensure_ascii=False)

    # 同一张未绑定图不能替代题干：题干为空时整题拒绝。
    payload["stem_text"] = None
    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(payload, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE


def test_projection_rejects_illegal_uuid_and_non_string_formula() -> None:
    illegal_uuid = source_payload()
    illegal_uuid["figures"][0]["artifact_id"] = "not-a-uuid"
    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(illegal_uuid, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE

    non_string_formula = source_payload()
    non_string_formula["formulas"] = {"inline": ["x^2", 1]}
    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(non_string_formula, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE

    scalar_formula = source_payload()
    scalar_formula["formulas"] = "x^2"
    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(scalar_formula, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE


def test_projection_keeps_legal_formula_groups_and_rejects_duplicate_options() -> None:
    payload = source_payload()
    payload["stem_text"] = "计算。"
    payload["options_json"] = {"options": [{"label": "A", "text": "1"}]}
    payload["figures"] = []
    payload["formulas"] = {
        "latex": "a+b",
        "inline": ["x^2"],
        "block": ["\\frac{1}{2}"],
        "model": {"score": "LEAK_MODEL"},
    }

    body = project_blind_question(payload, course_scope="hs_required").model_dump(
        mode="json"
    )
    assert body["formulas"] == ["a+b", "x^2", "\\frac{1}{2}"]
    assert "LEAK_MODEL" not in json.dumps(body, ensure_ascii=False)

    duplicate = copy.deepcopy(payload)
    duplicate["options_json"] = {
        "options": [
            {"label": "A", "text": "1"},
            {"label": "A", "text": "2"},
        ]
    }
    with pytest.raises(BusinessError) as excinfo:
        project_blind_question(duplicate, course_scope="hs_required")
    assert excinfo.value.code is ErrorCode.INVALID_FILE


def test_projection_projects_legacy_option_shapes_without_guessing_figures() -> None:
    string_list = source_payload()
    string_list["stem_text"] = "下列正确的是。"
    string_list["options_json"] = ["甲", "乙"]
    string_list["figures"] = []

    body = project_blind_question(string_list, course_scope="hs_required").model_dump(
        mode="json"
    )
    assert body["options"] == [
        {"label": None, "text": "甲"},
        {"label": None, "text": "乙"},
    ]

    label_map = source_payload()
    label_map["stem_text"] = "下列正确的是。"
    label_map["options_json"] = {"A": "甲", "B": "乙"}
    label_map["figures"] = []

    body = project_blind_question(label_map, course_scope="hs_required").model_dump(
        mode="json"
    )
    assert body["options"] == [
        {"label": "A", "text": "甲"},
        {"label": "B", "text": "乙"},
    ]


# ---------------------------------------------------------------------------
# 1.1 严格输入：未知字段、布尔/负/字符串版本与 reason 边界
# ---------------------------------------------------------------------------


def test_unknown_input_and_non_integer_version_are_rejected() -> None:
    with pytest.raises(ValidationError):
        CreateReferenceInput.model_validate(
            {
                "request_key": REQUEST_KEY,
                "course_scope": "hs_required",
                "owner_id": "forged",
            }
        )
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(expected_version=True))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(expected_version="1"))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(expected_version=-1))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(grade="easy "))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(contaminated="false"))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(entry_id="not-a-uuid"))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(content_hash="A" * 64))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(content_hash="a" * 63))
    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(owner_id="forged"))


def test_label_reason_boundary_and_trim() -> None:
    kept = LabelInput.model_validate(_label_input(reason="x" * 600))
    assert kept.reason == "x" * 600
    assert kept.grade == "medium"

    with pytest.raises(ValidationError):
        LabelInput.model_validate(_label_input(reason="x" * 601))

    trimmed = LabelInput.model_validate(_label_input(reason="  说明  "))
    assert trimmed.reason == "说明"

    empty = LabelInput.model_validate(_label_input(reason="   "))
    assert empty.reason == ""


def test_create_input_rejects_non_uuid_request_key_and_bad_scope() -> None:
    with pytest.raises(ValidationError):
        CreateReferenceInput.model_validate(
            {"request_key": "not-a-uuid", "course_scope": "hs_required"}
        )
    with pytest.raises(ValidationError):
        CreateReferenceInput.model_validate(
            {"request_key": REQUEST_KEY, "course_scope": "college"}
        )


# ---------------------------------------------------------------------------
# 人工标签处置矩阵
# ---------------------------------------------------------------------------


def test_uncertain_and_flags_do_not_become_medium() -> None:
    assert label_disposition(
        "uncertain", contaminated=False, content_error=False, solution_conflict=False
    ) == ("review_required", ("uncertain",))
    assert label_disposition(
        "medium", contaminated=True, content_error=False, solution_conflict=True
    ) == ("review_required", ("contaminated", "solution_conflict"))
    assert label_disposition(
        "hard", contaminated=False, content_error=False, solution_conflict=False
    ) == ("usable_development", ())


@pytest.mark.parametrize("grade", ["easy", "medium", "hard", "uncertain"])
@pytest.mark.parametrize("contaminated", [False, True])
@pytest.mark.parametrize("content_error", [False, True])
@pytest.mark.parametrize("solution_conflict", [False, True])
def test_label_disposition_matrix(
    grade: str,
    contaminated: bool,
    content_error: bool,
    solution_conflict: bool,
) -> None:
    expected_reasons = tuple(
        name
        for name, present in (
            ("uncertain", grade == "uncertain"),
            ("contaminated", contaminated),
            ("content_error", content_error),
            ("solution_conflict", solution_conflict),
        )
        if present
    )
    expected = (
        "review_required" if expected_reasons else "usable_development",
        expected_reasons,
    )
    assert (
        label_disposition(
            grade,
            contaminated=contaminated,
            content_error=content_error,
            solution_conflict=solution_conflict,
        )
        == expected
    )


# ---------------------------------------------------------------------------
# 确定性抽样与覆盖汇总
# ---------------------------------------------------------------------------


def test_sampler_deduplicates_before_coverage_and_is_permutation_invariant() -> None:
    a = _candidate(1, "choice", "same", knowledge=("unknown",))
    b = _candidate(2, "proof", "same", knowledge=("unknown",))
    c = _candidate(3, "subjective", None, knowledge=("unknown",))

    result = select_reference_candidates([b, c, a], seed=SEED)
    assert {row.question_id for row in result} == {a.question_id, c.question_id}
    assert result == select_reference_candidates([a, b, c], seed=SEED)
    assert select_reference_candidates([], seed=SEED) == ()

    by_axis = {
        row.axis: row for row in summarize_coverage([b, c, a], result)
    }
    assert by_axis["question_type"].candidate_strata_count == 2
    assert by_axis["question_type"].covered_strata_count == 2
    assert by_axis["question_type"].uncovered_strata_count == 0
    assert by_axis["knowledge"].unknown_candidate_count == 2
    assert by_axis["knowledge"].unknown_sample_count == 2


def test_deduplicate_keeps_min_uuid_representative_per_fingerprint() -> None:
    a = _candidate(1, "choice", "same")
    b = _candidate(2, "proof", "same")
    c = _candidate(3, "subjective", None)
    d = _candidate(4, "fill_blank", None)

    assert deduplicate_reference_candidates([b, d, a, c]) == (a, c, d)
    # 相同记录重复出现只保留一份。
    assert deduplicate_reference_candidates([a, a]) == (a,)

    conflicting = _candidate(1, "proof", "other")
    with pytest.raises(ValueError):
        deduplicate_reference_candidates([a, conflicting])
    with pytest.raises(ValueError):
        select_reference_candidates([a, conflicting], seed=SEED)


def test_sampler_caps_at_twenty_from_twenty_two_and_handles_single_candidate() -> None:
    pool = _pool(22)

    result = select_reference_candidates(pool, seed=SEED)
    assert len(result) == 20
    assert len({row.question_id for row in result}) == 20
    assert {row.question_id for row in result}.issubset(
        {row.question_id for row in pool}
    )
    assert result == select_reference_candidates(list(reversed(pool)), seed=SEED)
    assert result == select_reference_candidates(pool, seed=SEED)

    by_axis = {row.axis: row for row in summarize_coverage(pool, result)}
    for axis in COVERAGE_AXES:
        row = by_axis[axis]
        assert (
            row.covered_strata_count + row.uncovered_strata_count
            == row.candidate_strata_count
        )
        assert row.unknown_sample_count <= row.unknown_candidate_count
        assert row.unknown_sample_count <= 20
    assert by_axis["question_type"].candidate_strata_count == 4
    assert by_axis["question_type"].covered_strata_count == 4
    assert by_axis["question_type"].uncovered_strata_count == 0
    assert by_axis["knowledge"].candidate_strata_count == 3
    assert by_axis["knowledge"].covered_strata_count == 3

    single = _pool(1)
    selected = select_reference_candidates(single, seed=SEED)
    assert len(selected) == 1
    single_by_axis = {row.axis: row for row in summarize_coverage(single, selected)}
    for axis in COVERAGE_AXES:
        row = single_by_axis[axis]
        assert row.candidate_strata_count == 1
        assert row.covered_strata_count == 1
        assert row.uncovered_strata_count == 0
    assert single_by_axis["knowledge"].unknown_candidate_count == 0


def test_sampler_selection_order_is_ranked_and_reproducible() -> None:
    pool = _pool(6)

    selected = select_reference_candidates(pool, seed=SEED, target_count=4)
    assert len(selected) == 4

    ranks = [
        (sha256(f"{SEED}:{row.question_id}".encode()).hexdigest(), row.question_id)
        for row in selected
    ]
    assert ranks == sorted(ranks)

    again = select_reference_candidates(pool, seed=SEED, target_count=4)
    assert selected == again


def test_sampler_rejects_invalid_seed_and_target_count() -> None:
    pool = _pool(3)
    for bad_seed in ("a" * 63, "a" * 65, "A" * 64, "g" * 64, "", 123):
        with pytest.raises(ValueError):
            select_reference_candidates(pool, seed=bad_seed)  # type: ignore[arg-type]

    for bad_target in (0, 21, -1, True, "20"):
        with pytest.raises(ValueError):
            select_reference_candidates(
                pool, seed=SEED, target_count=bad_target  # type: ignore[arg-type]
            )


def test_coverage_counts_unknown_once_per_question_not_per_token() -> None:
    row = _candidate(
        7,
        "subjective",
        "fp-7",
        knowledge=("unknown",),
        multipart=("unknown",),
        figures=("unknown",),
        source=("unknown",),
        raw_score=("unknown",),
    )

    by_axis = {item.axis: item for item in summarize_coverage([row], [row])}
    for axis in COVERAGE_AXES:
        assert by_axis[axis].candidate_strata_count == 1
        # 题型轴由 question_type 精确给出，不产生 unknown 层。
        expected_unknown = 0 if axis == "question_type" else 1
        assert by_axis[axis].unknown_candidate_count == expected_unknown
        assert by_axis[axis].unknown_sample_count == expected_unknown

    multi_knowledge = _candidate(
        8,
        "proof",
        "fp-8",
        knowledge=("k1", "k2"),
        multipart=("unknown",),
    )
    by_axis = {
        item.axis: item
        for item in summarize_coverage([multi_knowledge], [multi_knowledge])
    }
    assert by_axis["knowledge"].candidate_strata_count == 2
    assert by_axis["knowledge"].covered_strata_count == 2
    assert by_axis["knowledge"].unknown_candidate_count == 0
    assert by_axis["multipart"].unknown_candidate_count == 1


def test_summarize_coverage_rejects_sample_outside_fixed_pool() -> None:
    pool = _pool(3)
    outsider = _candidate(99, "choice", "fp-99")

    with pytest.raises(ValueError):
        summarize_coverage(pool, [outsider])
    with pytest.raises(ValueError):
        summarize_coverage(pool, [pool[0], pool[0]])


# ---------------------------------------------------------------------------
# 计数字段与创建结果状态
# ---------------------------------------------------------------------------


def test_count_fields_enforce_min_20_and_shortfall() -> None:
    assert CountFields(
        requested_count=20, available_count=22, actual_count=20, shortfall_count=0
    ).actual_count == 20
    assert CountFields(
        requested_count=20, available_count=1, actual_count=1, shortfall_count=19
    ).shortfall_count == 19
    assert CountFields(
        requested_count=20, available_count=0, actual_count=0, shortfall_count=20
    ).available_count == 0

    with pytest.raises(ValidationError):
        CountFields(
            requested_count=20, available_count=22, actual_count=19, shortfall_count=1
        )
    with pytest.raises(ValidationError):
        CountFields(
            requested_count=20, available_count=22, actual_count=20, shortfall_count=1
        )
    with pytest.raises(ValidationError):
        CountFields(
            requested_count=21, available_count=22, actual_count=20, shortfall_count=0
        )
    with pytest.raises(ValidationError):
        CountFields(
            requested_count=20, available_count=-1, actual_count=0, shortfall_count=20
        )
    with pytest.raises(ValidationError):
        CountFields(
            requested_count=20, available_count=22, actual_count=21, shortfall_count=0
        )


def test_reference_summary_requires_ordered_six_axis_coverage() -> None:
    valid = _reference_summary()
    assert tuple(row.axis for row in valid.coverage) == COVERAGE_AXES

    base = _reference_summary().model_dump()
    with pytest.raises(ValidationError):
        ReferenceSummary.model_validate(
            {**base, "coverage": list(reversed(base["coverage"]))}
        )

    with pytest.raises(ValidationError):
        ReferenceSummary.model_validate(
            {**base, "coverage": base["coverage"][:-1]}
        )

    unknown_overflow = [
        CoverageSummary(
            axis=axis,
            candidate_strata_count=1,
            covered_strata_count=1,
            uncovered_strata_count=0,
            unknown_candidate_count=22,
            unknown_sample_count=21,
        )
        for axis in COVERAGE_AXES
    ]
    with pytest.raises(ValidationError):
        ReferenceSummary.model_validate(
            {
                **base,
                "coverage": [row.model_dump() for row in unknown_overflow],
            }
        )


def test_create_result_status_matches_actual_count_and_reference_set() -> None:
    empty = CreateReferenceResult(
        result_status="empty",
        requested_count=20,
        available_count=0,
        actual_count=0,
        shortfall_count=20,
        reference_set=None,
    )
    assert empty.reference_set is None

    partial_ref = _reference_summary(available_count=1, actual_count=1)
    partial = CreateReferenceResult(
        result_status="partial",
        requested_count=20,
        available_count=1,
        actual_count=1,
        shortfall_count=19,
        reference_set=partial_ref,
    )
    assert partial.reference_set is not None
    assert partial.reference_set.actual_count == 1

    complete_ref = _reference_summary(available_count=20, actual_count=20)
    complete = CreateReferenceResult(
        result_status="complete",
        requested_count=20,
        available_count=20,
        actual_count=20,
        shortfall_count=0,
        reference_set=complete_ref,
    )
    assert complete.result_status == "complete"

    with pytest.raises(ValidationError):
        CreateReferenceResult(
            result_status="empty",
            requested_count=20,
            available_count=0,
            actual_count=0,
            shortfall_count=20,
            reference_set=partial_ref,
        )
    with pytest.raises(ValidationError):
        CreateReferenceResult(
            result_status="complete",
            requested_count=20,
            available_count=20,
            actual_count=20,
            shortfall_count=0,
            reference_set=None,
        )
    with pytest.raises(ValidationError):
        CreateReferenceResult(
            result_status="partial",
            requested_count=20,
            available_count=2,
            actual_count=2,
            shortfall_count=18,
            reference_set=partial_ref,
        )
    with pytest.raises(ValidationError):
        CreateReferenceResult(
            result_status="partial",
            requested_count=20,
            available_count=1,
            actual_count=1,
            shortfall_count=19,
            reference_set=_reference_summary(available_count=2, actual_count=2),
        )


# ---------------------------------------------------------------------------
# 响应模型：审核进度、标签视图、条目游标、标注结果与参考集/列表视图
# ---------------------------------------------------------------------------


def _blind_question(
    *, course_scope: str = "hs_required", question_type: str = "choice"
) -> BlindQuestion:
    """构造最小合法盲审题目。"""

    return BlindQuestion(
        question_type=question_type,
        course_scope=course_scope,
        stem_text="题干",
        options=[BlindOption(label="A", text="选项A")],
        answer_text="A",
        solution_text=None,
        notes_text=None,
        formulas=[],
        figures=[],
    )


def _label_data(**overrides: object) -> dict[str, object]:
    """按标签自身字段推导合法排除状态，再叠加需要破坏的覆盖项。"""

    grade = str(overrides.get("grade", "medium"))
    contaminated = bool(overrides.get("contaminated", False))
    content_error = bool(overrides.get("content_error", False))
    solution_conflict = bool(overrides.get("solution_conflict", False))
    expected = [
        name
        for name, present in (
            ("uncertain", grade == "uncertain"),
            ("contaminated", contaminated),
            ("content_error", content_error),
            ("solution_conflict", solution_conflict),
        )
        if present
    ]
    data: dict[str, object] = {
        "id": UUID(int=200),
        "version": 1,
        "phase": "blind",
        "grade": grade,
        "reason": "",
        "contaminated": contaminated,
        "content_error": content_error,
        "solution_conflict": solution_conflict,
        "exclusion_reasons": expected,
        "disposition": "review_required" if expected else "usable_development",
        "created_at": "2026-11-13T00:00:00Z",
    }
    data.update(overrides)
    return data


def _label_view(**overrides: object) -> LabelView:
    return LabelView.model_validate(_label_data(**overrides))


def _progress(
    *,
    total: int = 2,
    reviewed: int = 1,
    unreviewed: int | None = None,
    usable_development: int | None = None,
    review_required: int | None = None,
) -> ReviewProgress:
    """构造一致的审核进度；破坏性用例直接构造模型。"""

    unreviewed = total - reviewed if unreviewed is None else unreviewed
    usable_development = reviewed if usable_development is None else usable_development
    review_required = (
        reviewed - usable_development if review_required is None else review_required
    )
    return ReviewProgress(
        total=total,
        reviewed=reviewed,
        unreviewed=unreviewed,
        usable_development=usable_development,
        review_required=review_required,
    )


def _entry(
    position: int = 1,
    *,
    entry_id: int | None = None,
    label: LabelView | None = None,
    label_version: int | None = None,
    course_scope: str = "hs_required",
) -> BlindEntryView:
    entry_id = 300 + position if entry_id is None else entry_id
    label_version = (
        (0 if label is None else label.version)
        if label_version is None
        else label_version
    )
    return BlindEntryView(
        id=UUID(int=entry_id),
        position=position,
        question=_blind_question(course_scope=course_scope),
        latest_label=label,
        label_version=label_version,
    )


def _reference_view(
    *, actual: int = 2, labels: list[LabelView | None] | None = None
) -> ReferenceView:
    """构造条目、课程口径与进度自洽的参考集视图。"""

    labels = [None] * actual if labels is None else labels
    assert len(labels) == actual
    entries = [_entry(index + 1, label=label) for index, label in enumerate(labels)]
    reviewed = sum(label is not None for label in labels)
    review_required = sum(
        label is not None and label.disposition == "review_required"
        for label in labels
    )
    return ReferenceView(
        reference_set=_reference_summary(available_count=actual, actual_count=actual),
        progress=ReviewProgress(
            total=actual,
            reviewed=reviewed,
            unreviewed=actual - reviewed,
            usable_development=reviewed - review_required,
            review_required=review_required,
        ),
        entries=entries,
    )


def _summary_with_id(value: int) -> ReferenceSummary:
    return _reference_summary(available_count=1, actual_count=1).model_copy(
        update={"id": UUID(int=value)}
    )


def test_review_progress_requires_consistent_totals() -> None:
    progress = _progress()
    assert (
        progress.total,
        progress.reviewed,
        progress.unreviewed,
        progress.usable_development,
        progress.review_required,
    ) == (2, 1, 1, 1, 0)

    zero = _progress(total=0, reviewed=0)
    assert (zero.unreviewed, zero.usable_development, zero.review_required) == (0, 0, 0)

    with pytest.raises(ValidationError):
        ReviewProgress(
            total=2, reviewed=1, unreviewed=2, usable_development=1, review_required=0
        )
    with pytest.raises(ValidationError):
        ReviewProgress(
            total=2, reviewed=1, unreviewed=1, usable_development=0, review_required=0
        )
    with pytest.raises(ValidationError):
        ReviewProgress(
            total=21, reviewed=0, unreviewed=21, usable_development=0, review_required=0
        )
    with pytest.raises(ValidationError):
        ReviewProgress(
            total=-1, reviewed=0, unreviewed=-1, usable_development=0, review_required=0
        )
    with pytest.raises(ValidationError):
        ReviewProgress.model_validate(
            {
                "total": 2,
                "reviewed": 1,
                "unreviewed": 1,
                "usable_development": 1,
                "review_required": 0,
                "note": "unknown",
            }
        )


def test_label_view_derives_disposition_and_rejects_mismatch() -> None:
    usable = _label_view()
    assert usable.exclusion_reasons == []
    assert usable.disposition == "usable_development"
    assert usable.phase == "blind"

    uncertain = _label_view(
        grade="uncertain",
        contaminated=True,
        content_error=True,
        solution_conflict=True,
    )
    assert uncertain.exclusion_reasons == [
        "uncertain",
        "contaminated",
        "content_error",
        "solution_conflict",
    ]
    assert uncertain.disposition == "review_required"

    hard = _label_view(grade="hard", contaminated=True, content_error=True)
    assert hard.exclusion_reasons == ["contaminated", "content_error"]
    assert hard.disposition == "review_required"

    for overrides in (
        {"grade": "uncertain", "exclusion_reasons": []},
        {"contaminated": True, "exclusion_reasons": []},
        {
            "contaminated": True,
            "content_error": True,
            "exclusion_reasons": ["content_error", "contaminated"],
        },
        {"disposition": "review_required"},
        {"phase": "public"},
        {"version": 0},
        {"reason": "x" * 601},
        {"unknown": "field"},
    ):
        with pytest.raises(ValidationError):
            LabelView.model_validate(_label_data(**overrides))


def test_label_view_accepts_attribute_rows() -> None:
    row = SimpleNamespace(**_label_data(grade="hard", contaminated=True))
    label = LabelView.model_validate(row)
    assert label.grade == "hard"
    assert label.exclusion_reasons == ["contaminated"]
    assert label.disposition == "review_required"


def test_blind_entry_view_keeps_label_cursor_and_whitelist() -> None:
    entry = _entry(1)
    assert set(entry.model_dump()) == {
        "id",
        "position",
        "question",
        "latest_label",
        "label_version",
    }
    assert entry.label_version == 0
    assert entry.latest_label is None
    assert set(entry.question.model_dump()) == {
        "question_type",
        "course_scope",
        "stem_text",
        "options",
        "answer_text",
        "analysis_text",
        "solution_text",
        "key_point_text",
        "notes_text",
        "formulas",
        "figures",
    }

    labeled = _entry(2, label=_label_view(version=3))
    assert labeled.label_version == 3
    assert labeled.latest_label is not None
    assert labeled.latest_label.version == 3

    with pytest.raises(ValidationError):
        _entry(1, label_version=1)
    with pytest.raises(ValidationError):
        _entry(1, label=_label_view(version=3), label_version=2)
    with pytest.raises(ValidationError):
        _entry(0)
    with pytest.raises(ValidationError):
        _entry(21)
    with pytest.raises(ValidationError):
        BlindEntryView.model_validate(
            {**_entry(1).model_dump(), "snapshot_id": str(UUID(int=9))}
        )


def test_label_result_binds_entry_and_content_hash() -> None:
    result = LabelResult(
        set_id=UUID(int=100),
        entry_id=UUID(int=301),
        content_hash=CONTENT_HASH,
        label=_label_view(),
        progress=_progress(),
    )
    assert result.label.disposition == "usable_development"
    assert result.content_hash == CONTENT_HASH

    for bad_hash in (CONTENT_HASH.upper(), "b" * 63, "b" * 65, "g" * 64):
        with pytest.raises(ValidationError):
            LabelResult(
                set_id=UUID(int=100),
                entry_id=UUID(int=301),
                content_hash=bad_hash,
                label=_label_view(),
                progress=_progress(),
            )
    with pytest.raises(ValidationError):
        LabelResult(
            set_id=UUID(int=100),
            entry_id=UUID(int=301),
            content_hash=CONTENT_HASH,
            label=LabelView.model_validate(
                _label_data(grade="uncertain", exclusion_reasons=[])
            ),
            progress=_progress(),
        )
    with pytest.raises(ValidationError):
        LabelResult.model_validate(
            {
                "set_id": str(UUID(int=100)),
                "entry_id": str(UUID(int=301)),
                "content_hash": CONTENT_HASH,
                "label": _label_view().model_dump(),
                "progress": _progress().model_dump(),
                "extra": 1,
            }
        )


def test_reference_view_requires_entry_count_and_progress_consistency() -> None:
    unlabeled = _reference_view()
    assert len(unlabeled.entries) == 2
    assert unlabeled.progress.reviewed == 0

    usable = _reference_view(labels=[_label_view(), None])
    assert (usable.progress.reviewed, usable.progress.review_required) == (1, 0)

    uncertain = _reference_view(labels=[_label_view(grade="uncertain"), None])
    assert (uncertain.progress.reviewed, uncertain.progress.review_required) == (1, 1)

    with pytest.raises(ValidationError, match="条目数与题量不一致"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(total=1, reviewed=0),
            entries=[_entry(1)],
        )
    with pytest.raises(ValidationError, match="条目数与题量不一致"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(total=3, reviewed=0),
            entries=[_entry(1), _entry(2)],
        )
    with pytest.raises(ValidationError, match="条目序号或ID重复"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(total=2, reviewed=0),
            entries=[_entry(2), _entry(1)],
        )
    with pytest.raises(ValidationError, match="条目序号或ID重复"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(total=2, reviewed=0),
            entries=[_entry(1, entry_id=301), _entry(2, entry_id=301)],
        )
    with pytest.raises(ValidationError, match="审核课程口径不一致"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(total=2, reviewed=0),
            entries=[_entry(1), _entry(2, course_scope="hs_required_plus_selective")],
        )
    with pytest.raises(ValidationError, match="最新标签与进度不一致"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(total=2, reviewed=0),
            entries=[_entry(1, label=_label_view()), _entry(2)],
        )
    with pytest.raises(ValidationError, match="最新标签与进度不一致"):
        ReferenceView(
            reference_set=_reference_summary(available_count=2, actual_count=2),
            progress=_progress(
                total=2, reviewed=1, usable_development=1, review_required=0
            ),
            entries=[_entry(1, label=_label_view(grade="uncertain")), _entry(2)],
        )


def test_reference_list_enforces_page_bounds_and_unique_ids() -> None:
    first = _summary_with_id(101)
    second = _summary_with_id(102)
    page = ReferenceList(items=[first, second], total=2, page=1, page_size=20)
    assert [item.id for item in page.items] == [UUID(int=101), UUID(int=102)]

    empty = ReferenceList(items=[], total=0, page=1, page_size=20)
    assert empty.items == []

    full_page = ReferenceList(items=[first], total=1, page=1, page_size=100)
    assert full_page.page_size == 100

    with pytest.raises(ValidationError, match="列表分页或ID重复"):
        ReferenceList(items=[first, second], total=1, page=1, page_size=20)
    with pytest.raises(ValidationError, match="列表分页或ID重复"):
        ReferenceList(items=[first, second], total=2, page=1, page_size=1)
    with pytest.raises(ValidationError, match="列表分页或ID重复"):
        ReferenceList(items=[first, first], total=2, page=1, page_size=20)
    for bad in (
        {"page": 0},
        {"page_size": 0},
        {"page_size": 101},
        {"total": -1},
        {"next_page": 2},
    ):
        with pytest.raises(ValidationError):
            ReferenceList.model_validate(
                {
                    "items": [first.model_dump()],
                    "total": 1,
                    "page": 1,
                    "page_size": 20,
                    **bad,
                }
            )
