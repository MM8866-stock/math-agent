"""简化审核 compact-v2 契约与服务端门禁：纯值单测 + 最小真实引擎/缓存回归。

口径（contract.md）：compact 只是更简洁的 wire，门禁标准不降。原图已有答案但候选
字段为空、correction/source_conflict 仅建议、not_checked/not_applicable 不得绕过、
generated 只沿用原 generation_allowed 且不覆盖已有内容、身份与全部真图覆盖同原严格。
旧 v1 响应仍走原 evaluate 路径（tests/test_ai_review_contract.py 保持原样）。
"""

from __future__ import annotations

import json
from copy import deepcopy

import pytest

from app.models import ImportJob, QuestionCandidate
from app.services.imports.ai_review import current_ai_review_passed
from app.services.imports.ai_review_compact import (
    COMPACT_SCHEMA,
    serialize_compact_result,
)
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, public_model
from app.services.questions.content_provenance import serialize_ai_review
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_ai_review_engine import (  # 复用真实引擎夹具，避免复制一套 MinerU→识别流水线
    _confirmed_candidates,
    _review_response,
    _seed_review_binding,
)

INPUT_HASH = "a" * 64
BUNDLE_HASH = "b" * 64
PDF_CONTEXT = {"pipeline_version": "mineru-region-v1", "source_edition": None}


@pytest.fixture
def compact_sessions(clean_business_tables):
    """本文件自己的真实库会话；不导入其他测试模块的 fixture，避免名字冲突。"""

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import NullPool

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _request(
    *,
    answer_text: str | None = None,
    solution_text: str | None = None,
    answer_state: str = "source_absent",
    solution_state: str = "source_absent",
    question_type: str = "subjective",
    options_json: object = None,
    figure_assets: list | None = None,
    parts: tuple[tuple[str, str], ...] = (("stem", "question"),),
) -> dict:
    """与 prepare_request 同形状的纯值请求；compact 请求字段与 v1 相同，只换响应形状。"""

    return {
        "schema": "question-ai-review-v1",
        "job_id": "job-1",
        "candidate_id": "cand-1",
        "question_key": "q0001",
        "bundle_hash": BUNDLE_HASH,
        "input_content_hash": INPUT_HASH,
        "candidate": {
            "question_type": question_type,
            "stem_text": "题干",
            "options_json": options_json,
            "answer_text": answer_text,
            "solution_text": solution_text,
            "formulas": None,
            "figures": None,
        },
        "source_context": dict(PDF_CONTEXT),
        "content_provenance": {},
        "bundle": {
            "question_key": "q0001", "question_no": "1", "bundle_hash": BUNDLE_HASH,
            "answer_state": answer_state, "solution_state": solution_state,
            "answer_in_source": None, "solution_in_source": None, "problems": [],
            "parts": [
                {"part_id": part_id, "role": role, "page_no": 1, "rect": [0, 0, 10, 10],
                 "image_sha256": "c" * 64, "kind": "question_render"}
                for part_id, role in parts
            ],
            "figure_assets": list(figure_assets or []),
        },
        "images": [
            {"image_id": f"part:{part_id}", "role": role, "sha256": "c" * 64,
             "mime_type": "image/png", "data": b"\x89PNG\r\n\x1a\n"}
            for part_id, role in parts
        ],
        "model": public_model({"binding_id": "b1", "config_version": 1, "model_name": "m",
                               "provider_id": "p1", "provider_version": 1,
                               "process_policy_version": 1}),
    }


def _evidence(request: dict) -> dict:
    return {"image_ids": [request["images"][0]["image_id"]], "observation": "真实图片中的短证据"}


def _compact(request: dict, **overrides) -> dict:
    """一份「全部正常且可生成」的 compact 响应，测试按需覆盖单点。"""

    payload = {
        "schema_version": COMPACT_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
            "answer_correctness": "correct",
            "solution_consistency": "consistent",
        },
        "source_content": {"answer": "absent", "solution": "absent"},
        "field_checks": {
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
            "solution_text": "missing", "figures": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
        "generated_content": {
            "answer_text": {"text": "42", "source": "ai_generated", "reason": "原图无答案，独立求解"},
            "solution_text": {"text": "因为 6×7=42", "source": "ai_generated", "reason": "原图无解析，独立推导"},
        },
    }
    payload.update(overrides)
    return payload


def _response_all_present(request: dict, **overrides) -> dict:
    """已存在非空答案、只需核对的一致性响应。"""

    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "ok",
            "solution_text": "missing", "figures": "not_applicable",
        },
        generated_content={
            "answer_text": None,
            "solution_text": {"text": "推导", "source": "ai_generated", "reason": "原图无解析"},
        },
    )
    payload.update(overrides)
    return payload


def _codes(decision) -> set[str]:
    return {issue["code"] for issue in decision.issues}


def _evaluate(payload: dict, request: dict, blockers: list[str] | None = None):
    return evaluate_response(payload, request, blockers=blockers or [])


# ---------------------------------------------------------------- 正常路径


def test_all_fields_present_passes_without_generating():
    """原图答案、解析齐全且数学正确时，只核对不生成，结果正常通过。"""

    request = _request(
        answer_text="42", solution_text="因为 6×7=42",
        answer_state="selected", solution_state="selected",
        parts=(("stem", "question"), ("answer", "answer"), ("solution", "solution")),
    )
    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "present"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "ok",
            "solution_text": "ok", "figures": "not_applicable",
        },
        generated_content={"answer_text": None, "solution_text": None},
    )
    decision = _evaluate(payload, request)
    assert decision.status == "passed" and decision.issues == []
    assert decision.additions == {}
    assert decision.result is not None
    assert set(decision.result) == {
        "content_checks", "source_content", "field_checks", "corrections",
        "source_conflicts", "issues", "generated_content",
    }
    assert set(decision.checks) == {
        "source_completeness", "question_completeness", "figure_correspondence",
        "transcription", "options_and_formulas", "answer_presence", "solution_presence",
        "solvable", "answer_correctness", "solution_consistency",
    }
    # 正常项不需要模型逐项证据，投影只来自枚举。
    assert all(
        check["evidence"] and check["image_ids"] == [] and check.get("_states")
        for check in decision.checks.values()
    )
    assert decision.checks["source_completeness"]["evidence"] == "原图完整"
    assert decision.checks["answer_correctness"]["evidence"] == "答案正确"
    assert decision.checks["solution_consistency"]["evidence"] == "解析一致"
    assert "图文转写一致" in decision.checks["transcription"]["evidence"]


def test_existing_answer_is_only_verified_and_missing_solution_generated():
    """已有非空答案只核对不覆盖；原图确无解析时按原权限补解析。"""

    request = _request(
        answer_text="42", answer_state="selected",
        parts=(("stem", "question"), ("answer", "answer")),
    )
    decision = _evaluate(_response_all_present(request), request)
    assert decision.status == "passed" and decision.additions == {"solution_text": "推导"}
    assert decision.result["generated_content"]["answer_text"] is None


def test_absent_source_with_generation_still_respects_generation_allowed():
    """无图/未选入/未送达时，即使模型声称 absent 并生成也不能补写。"""

    request = _request(answer_state="selected", solution_state="selected")
    try:
        decision = _evaluate(_compact(request), request)
    except ReviewFailure as error:
        # 契约允许格式拒绝或补阻断：未送审材料上的生成请求必须失败关闭。
        assert error.code == "ai_review_invalid_response"
    else:
        assert decision.status == "needs_review" and decision.additions == {}
        assert _codes(decision) >= {
            "ai_review_answer_source_unconfirmed", "ai_review_solution_source_unconfirmed",
        }


# ------------------------------------------------- 本次问题回归：数学正确但候选空


def test_answer_correct_but_candidate_empty_is_never_passed():
    """核心回归：答案数学正确、图含 C，但候选 answer_text 为空且存在原文修正建议。

    模型给出 answer_correctness=correct、field_checks.answer_text=missing 以及
    correction(original)+source_conflict；服务端必须转人工、additions 为空，
    不能自动清空/修正，也不能被「correct + field ok」吞掉。
    """

    request = _request(
        solution_text="解析：由勾股定理得 C", solution_state="selected",
        parts=(("stem", "question"), ("merged", "answer_solution")),
    )
    payload = _compact(
        request,
        content_checks={
            "source_completeness": "complete", "transcription": "consistent",
            "figure_correspondence": "not_applicable", "answer_correctness": "correct",
            "solution_consistency": "consistent",
        },
        source_content={"answer": "present", "solution": "present"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
            "solution_text": "ok", "figures": "not_applicable",
        },
        corrections=[{
            "field": "answer_text", "value": "C", "source": "original",
            "reason": "候选答案字段为空，但答案已存在于解析裁图中",
            "evidence": _evidence(request),
        }],
        source_conflicts=[{
            "field": "bundle.answer_state", "declared": "source_absent", "observed": "present",
            "evidence": _evidence(request),
        }],
        generated_content={"answer_text": None, "solution_text": None},
    )
    decision = _evaluate(payload, request)
    assert decision.status == "needs_review"
    assert decision.additions == {}
    assert _codes(decision) >= {"ai_review_correction_pending", "ai_review_source_conflict"}
    # correction 仅是建议：结果里保留建议，但绝不进入 additions。
    assert decision.result["corrections"][0]["value"] == "C"
    assert "answer_text" not in decision.additions


def test_field_ok_with_empty_candidate_answer_is_rejected():
    """answer_correctness=correct + field_checks.answer_text=ok 不能掩盖候选为空。"""

    request = _request()
    payload = _compact(
        request,
        content_checks={
            "source_completeness": "complete", "transcription": "consistent",
            "figure_correspondence": "not_applicable", "answer_correctness": "correct",
            "solution_consistency": "consistent",
        },
        source_content={"answer": "present", "solution": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "ok",
            "solution_text": "missing", "figures": "not_applicable",
        },
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


# --------------------------------------------------- not_checked / not_applicable


def test_not_checked_cannot_skip_existing_or_generated_answer():
    """答案已存在或将要生成时，answer_correctness=not_checked 不得通过。"""

    request = _request(
        answer_text="42", answer_state="selected",
        parts=(("stem", "question"), ("answer", "answer")),
    )
    payload = _response_all_present(
        request,
        content_checks={
            "source_completeness": "complete", "transcription": "consistent",
            "figure_correspondence": "not_applicable", "answer_correctness": "not_checked",
            "solution_consistency": "consistent",
        },
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)

    empty_request = _request()
    generated_payload = _compact(
        empty_request,
        content_checks={
            "source_completeness": "complete", "transcription": "consistent",
            "figure_correspondence": "not_applicable", "answer_correctness": "not_checked",
            "solution_consistency": "consistent",
        },
    )
    with pytest.raises(ReviewFailure):
        _evaluate(generated_payload, empty_request)


@pytest.mark.parametrize("field", ["stem_text", "answer_text", "solution_text"])
def test_not_applicable_cannot_skip_key_text_fields(field):
    """题干/答案/解析的关键文本字段不允许标 not_applicable。"""

    request = _request(
        answer_text="42", solution_text="解析",
        answer_state="selected", solution_state="selected",
        parts=(("stem", "question"), ("answer", "answer"), ("solution", "solution")),
    )
    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "present"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "ok",
            "solution_text": "ok", "figures": "not_applicable",
            **{field: "not_applicable"},
        },
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


def test_not_applicable_options_and_figures_require_absent_material():
    """选择题/确有配图时，选项或配图的 not_applicable 属跳过核对。"""

    choice = _request(question_type="choice", options_json=["A", "B"])
    with pytest.raises(ReviewFailure):
        _evaluate(_compact(choice), choice)

    figure_request = _request(figure_assets=[{
        "figure_id": "fig-1", "source_part_id": "stem", "page_no": 1,
        "rect": [0, 0, 1, 1], "sha256": "d" * 64, "kind": "question_figure",
    }])
    payload = _compact(figure_request)
    payload["content_checks"]["figure_correspondence"] = "not_applicable"
    with pytest.raises(ReviewFailure):
        _evaluate(payload, figure_request)


# --------------------------------------------- generated 与原文/已有内容互斥


def test_generation_never_overwrites_existing_content():
    """已有非空答案时回传 generated_content.answer_text 属覆盖企图，失败关闭。"""

    request = _request(
        answer_text="42", answer_state="selected",
        parts=(("stem", "question"), ("answer", "answer")),
    )
    payload = _response_all_present(
        request,
        generated_content={
            "answer_text": {"text": "43", "source": "ai_generated", "reason": "覆盖"},
            "solution_text": {"text": "推导", "source": "ai_generated", "reason": "补解析"},
        },
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


def test_generation_and_original_correction_are_mutually_exclusive():
    """同一字段既给原文 correction 又给 AI 生成属来源冒充。"""

    request = _request(
        answer_state="selected", parts=(("stem", "question"), ("answer", "answer")),
    )
    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
            "solution_text": "missing", "figures": "not_applicable",
        },
        corrections=[{
            "field": "answer_text", "value": "C", "source": "original",
            "reason": "原图已有答案", "evidence": _evidence(request),
        }],
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


# --------------------------------------------- 来源状态冲突与不确定必须显式


def test_source_absent_but_present_requires_conflict():
    """bundle 声明 source_absent、模型却观察 present 时，不能吞掉矛盾。"""

    request = _request()

    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
            "solution_text": "missing", "figures": "not_applicable",
        },
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


def test_source_conflict_must_match_bundle_and_observation():
    """冲突的 declared/observed 必须与 bundle 和 source_content 严格一致。"""

    request = _request(
        answer_state="selected", parts=(("stem", "question"), ("answer", "answer")),
    )
    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
            "solution_text": "missing", "figures": "not_applicable",
        },
        source_conflicts=[{
            "field": "bundle.answer_state", "declared": "source_absent", "observed": "present",
            "evidence": _evidence(request),
        }],
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


def test_uncertain_content_or_source_needs_specific_issue():
    """uncertain 字段与不确定的来源必须带具体 issue，否则不得放过。"""

    request = _request(
        answer_text="42", answer_state="selected",
        parts=(("stem", "question"), ("answer", "answer")),
    )
    payload = _response_all_present(request)
    payload["field_checks"]["answer_text"] = "uncertain"
    payload["generated_content"]["solution_text"] = None
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)

    source_payload = _response_all_present(
        request, source_content={"answer": "uncertain", "solution": "absent"}
    )
    with pytest.raises(ReviewFailure):
        _evaluate(source_payload, request)


def test_math_incorrect_or_inconsistent_never_passes():
    """数学错误/解析不一致即使模型正常枚举也必须转人工。"""

    request = _request(
        answer_text="42", solution_text="解析",
        answer_state="selected", solution_state="selected",
        parts=(("stem", "question"), ("answer", "answer"), ("solution", "solution")),
    )
    for name, state, issue_field in (
        ("answer_correctness", "incorrect", "answer_text"),
        ("solution_consistency", "inconsistent", "solution_text"),
    ):
        payload = _response_all_present(
            request,
            content_checks={
                "source_completeness": "complete", "transcription": "consistent",
                "figure_correspondence": "not_applicable", "answer_correctness": "correct",
                "solution_consistency": "consistent", **{name: state},
            },
            field_checks={
                "stem_text": "ok", "options_json": "not_applicable", "answer_text": "ok",
                "solution_text": "ok", "figures": "not_applicable",
            },
            generated_content={"answer_text": None, "solution_text": None},
            issues=[{
                "code": "math_problem", "field": issue_field, "certainty": "confirmed",
                "message": "答案或解析存在数学问题", "evidence": _evidence(request),
            }],
        )
        decision = _evaluate(payload, request)
        assert decision.status == "needs_review" and decision.additions == {}
        assert f"ai_review_{name}" in _codes(decision)


@pytest.mark.parametrize(
    "field,value",
    [("answer_text", ""), ("answer_text", "   "), ("stem_text", ""), ("options_json", "A,B")],
)
def test_correction_value_must_be_nonempty_text_or_object(field, value):
    """correction 的值必须是非空文本或结构化对象，且不能是 no-op。"""

    request = _request(
        answer_text="42", solution_text="解析",
        answer_state="selected", solution_state="selected",
        parts=(("stem", "question"), ("answer", "answer"), ("solution", "solution")),
    )
    fields = {"stem_text": "ok", "options_json": "ok", "answer_text": "ok",
              "solution_text": "ok", "figures": "not_applicable"}
    fields[field] = "missing"
    payload = _compact(
        request,
        source_content={"answer": "present", "solution": "present"},
        field_checks=fields,
        corrections=[{
            "field": field, "value": value, "source": "original",
            "reason": "归位", "evidence": _evidence(request),
        }],
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate(payload, request)


# ----------------------------------------------------------- 身份与真图覆盖


@pytest.mark.parametrize(
    "field,value",
    [("candidate_id", "other"), ("bundle_hash", "d" * 64), ("input_content_hash", "e" * 64)],
)
def test_identity_mismatch_is_rejected(field, value):
    request = _request()
    with pytest.raises(ReviewFailure) as error:
        _evaluate(_compact(request, **{field: value}), request)
    assert error.value.code == "ai_review_identity_mismatch"


def test_missing_duplicate_or_forged_images_are_rejected():
    """漏图、重复、伪造图片 ID 都按原严格覆盖规则拒绝。"""

    request = _request(parts=(("stem", "question"), ("answer", "answer")))
    with pytest.raises(ReviewFailure) as error:
        _evaluate(_compact(request, inspected_image_ids=["part:stem"]), request)
    assert error.value.code == "ai_review_image_coverage"
    with pytest.raises(ReviewFailure):
        _evaluate(_compact(request, inspected_image_ids=["part:stem", "part:stem"]), request)
    with pytest.raises(ReviewFailure):
        _evaluate(_compact(request, inspected_image_ids=["part:stem", "part:ghost"]), request)
    bad_evidence = _compact(request)
    bad_evidence["issues"] = [{
        "code": "x", "field": "answer_text", "certainty": "confirmed", "message": "疑问",
        "evidence": {"image_ids": ["part:ghost"], "observation": "伪造"},
    }]
    with pytest.raises(ReviewFailure):
        _evaluate(bad_evidence, request)


# ------------------------------------------------------------- 严格 JSON 形状


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        '{"a":1,"a":2}',
        '{"schema_version": "question-ai-review-compact-v2", "answer_correctness": NaN}',
        json.dumps(_compact(_request(), extra="x")),
        json.dumps({**_compact(_request()), "status": "passed"}),
    ],
)
def test_malformed_compact_responses_fail_closed(raw):
    """非法 JSON、重复键、NaN、额外字段（含旧整体 status）都失败关闭。"""

    with pytest.raises(ReviewFailure) as error:
        evaluate_response(raw, _request(), blockers=[])
    assert error.value.code == "ai_review_invalid_response"

    # 新请求显式声明 compact wire 后，旧 v1 形状不能被当成 fallback 放行。
    request = _request()
    legacy_v1 = _review_response(request, generated_answer="42", generated_solution="推导")
    marked = {**request, "response_schema": COMPACT_SCHEMA}
    with pytest.raises(ReviewFailure):
        evaluate_response(legacy_v1, marked, blockers=[])
    # 历史记录没有 marker，仍按原 v1 契约验证（旧缓存兼容，不因本次简化作废）。
    legacy_decision = evaluate_response(legacy_v1, request, blockers=[])
    assert legacy_decision.status == "passed"
    assert legacy_decision.result is None


# ------------------------------------------------------- result 白名单公开


def test_serialize_compact_result_whitelists_seven_groups_and_scrubs_private_keys():
    request = _request()
    result = _evaluate(_compact(request), request).result
    assert serialize_compact_result(result) == result
    # 七组之外、私有响应与凭证字段不能经由白名单打开。
    leaked = deepcopy(result)
    leaked["_validated_response"] = {"api_key": "secret"}
    leaked["raw_response"] = "secret"
    assert serialize_compact_result(leaked) is None
    assert serialize_compact_result({**result, "status": "passed"}) is None
    public = serialize_compact_result(result)
    structured = serialize_compact_result({
        **result,
        "corrections": [{
            "field": "options_json", "value": {"options": ["A"], "api_key": "secret"}, "source": "original",
            "reason": "归位", "evidence": {"image_ids": ["part:stem"], "observation": "图中选项"},
        }],
    })
    assert structured["corrections"][0]["value"] == {"options": ["A"]}
    # figures correction 的合法条目（artifact_id/path/role/option_label）完整保留，私有键剔除。
    figures = serialize_compact_result({
        **result,
        "corrections": [{
            "field": "figures", "source": "original", "reason": "归位配图",
            "value": {"figures": [{
                "figure_id": "fig-1", "artifact_id": "art-1", "path": "figures/1.png",
                "role": "question_figure", "option_label": "A", "caption": "图1",
                "api_key": "secret", "api_url": "https://example.invalid", "messages": ["raw"],
            }]},
            "evidence": {"image_ids": ["part:stem"], "observation": "图中 A 选项配图"},
        }],
    })
    assert figures["corrections"][0]["value"] == {"figures": [{
        "figure_id": "fig-1", "artifact_id": "art-1", "path": "figures/1.png",
        "role": "question_figure", "option_label": "A", "caption": "图1",
    }]}
    assert "secret" not in json.dumps(public, ensure_ascii=False)


def test_serialize_ai_review_keeps_v1_shape_and_adds_whitelisted_result_only_for_v2():
    """旧记录无 result 不变；v2 记录只公开白名单 result，不带私有键。"""

    legacy = {"schema": "question-ai-review-v1", "status": "passed", "checks": {"solvable": {"status": "passed"}}}
    public_legacy = serialize_ai_review(legacy)
    assert public_legacy is not None and "result" not in public_legacy

    request = _request()
    decision = _evaluate(_compact(request), request)
    record = {
        "schema": "question-ai-review-v1", "status": decision.status, "result": decision.result,
        "bundle_hash": BUNDLE_HASH, "input_content_hash": INPUT_HASH,
        "_validated_response": decision.response, "api_key": "secret",
        "messages": [{"role": "system", "content": "prompt"}],
    }
    public = serialize_ai_review(record)
    assert set(public["result"]) == {
        "content_checks", "source_content", "field_checks", "corrections",
        "source_conflicts", "issues", "generated_content",
    }
    dumped = json.dumps(public, ensure_ascii=False)
    assert "api_key" not in dumped and "_validated_response" not in dumped and "messages" not in dumped
    # 历史 v1 字段仍保留。
    assert public["schema"] == "question-ai-review-v1" and public["status"] == "passed"


# ------------------------------------------------- 最小真实引擎与旧缓存兼容


def _compact_response(request: dict) -> dict:
    """真实请求（图片由引擎读取）对应的 compact 响应：缺答案/解析时补全。"""

    return _compact(
        request,
        candidate_id=request["candidate_id"],
        bundle_hash=request["bundle_hash"],
        input_content_hash=request["input_content_hash"],
        inspected_image_ids=[image["image_id"] for image in request["images"]],
    )


def _legacy_review_cache(session, job, candidate, *, payload: dict) -> dict:
    """按基线 cd8cb74f 的 `_save` 形状构造历史缓存，只用于重放验收。

    当前 `_save` 已禁止新生成；这里不调用它，也不调用 run，只把「当年已保存的
    record + 已写内容 + 生成来源」按历史真值构造出来，验证 `current_ai_review_passed`
    仍能重放，而不是要求产品放回生成。
    """

    from datetime import datetime, timezone

    from app.services.imports import ai_review as review_module
    from app.services.imports.ai_review_contract import SCHEMA, canonical_hash, public_model
    from app.services.imports.ai_review_materials import image_manifest, prepare_request
    from app.services.questions.content_provenance import field_content_hash
    from app.services.questions.fingerprint import question_fingerprint
    from app.services.questions.source_review import content_hash_of

    binding = job.stage_inputs["ai_review"]["binding"]
    request = prepare_request(session, job, candidate, binding=binding)
    request.pop("response_schema", None)  # 历史请求没有 v3 标记
    blockers = [*review_module._blockers(candidate, job),
                *(review_module._problem_code(item) for item in request["bundle"].get("problems") or [])]
    decision = evaluate_response(payload, request, blockers=blockers)
    assert decision.status == "passed", decision.issues

    original = request["candidate"]
    input_hash = content_hash_of(candidate)
    claim_version = int(candidate.version)
    stamp = datetime.now(timezone.utc).isoformat()
    provenance = dict(request["content_provenance"])
    for field, value in decision.additions.items():
        setattr(candidate, field, value)
        provenance[field.removesuffix("_text")] = {
            "source": "ai_generated", "content_hash": field_content_hash(value),
            "model_name": binding["model_name"], "provider_id": binding["provider_id"],
            "generated_at": stamp, "review_schema": SCHEMA,
        }
    candidate.content_fingerprint = question_fingerprint({**original, **decision.additions})
    candidate.embedding_status = "stale"
    session.flush()

    content_hash = content_hash_of(candidate)
    evidence = dict(candidate.split_evidence)
    record = {
        "schema": SCHEMA, "status": decision.status, "issues": decision.issues,
        "checks": decision.checks, "bundle_hash": request["bundle_hash"],
        "input_content_hash": input_hash, "content_hash": content_hash,
        "model": public_model(binding), "reviewed_at": stamp,
        "candidate_id": str(candidate.id), "job_id": str(job.id),
        "candidate_version": claim_version, "result_version": claim_version + 1,
        "config_fingerprint": review_module._configuration(job.stage_inputs),
        "source_fingerprint": review_module._material_pointer(candidate, job),
        "input_fingerprint": canonical_hash({
            "config": review_module._configuration(job.stage_inputs),
            "source": review_module._material_pointer(candidate, job),
            "bundle": request["bundle_hash"], "content": input_hash,
        }),
        "attempt_token": "legacy-cache", "model_calls": 0, "logical_call_id": None,
        "_original_content": original, "_primary_content": original,
        "_validated_response": decision.response, "_attempts": [],
        "_source_context": request["source_context"],
        "_input_provenance": request["content_provenance"],
        "_bundle": request["bundle"], "_image_manifest": image_manifest(request),
    }
    if decision.result is not None:
        record["result"] = decision.result
    evidence["content_hash"] = content_hash
    evidence["content_provenance"] = provenance
    evidence["ai_review"] = record
    candidate.split_evidence = evidence
    session.flush()
    return record


def test_legacy_v2_cache_with_generation_still_replays(compact_sessions, tmp_path, monkeypatch):
    """历史 compact-v2 缓存（含已生成答案/解析与来源）重放仍成立，无追溯撤销。"""

    with compact_sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        target = candidates[0]
        legacy_request = None

        from app.services.imports.ai_review_materials import prepare_request
        legacy_request = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"],
        )
        legacy_request.pop("response_schema", None)
        payload = _compact_response(legacy_request)
        _legacy_review_cache(session, job, target, payload=payload)
        session.commit()

        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert "response_schema" not in record, "历史缓存没有 v3 标记"
        assert record["status"] == "passed"
        assert row.answer_text == "42" and row.solution_text == "因为 6×7=42"
        assert current_ai_review_passed(row, job) is True
        assert row.split_evidence["content_provenance"]["answer"]["source"] == "ai_generated"
        public = serialize_ai_review(record)
        assert public["result"]["generated_content"]["answer_text"]["text"] == "42"
        # 新 v3 请求不能把旧 compact 响应当作降级通过。
        from app.services.imports.ai_review_transcription import TRANSCRIPTION_SCHEMA

        with pytest.raises(ReviewFailure):
            evaluate_response(
                payload, {**legacy_request, "response_schema": TRANSCRIPTION_SCHEMA}, blockers=[],
            )


def test_legacy_v1_cache_with_generation_still_replays(compact_sessions, tmp_path, monkeypatch):
    """历史 v1 缓存（无 schema_version）重放仍成立，旧结果不被新契约作废。"""

    with compact_sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        target = candidates[0]

        from app.services.imports.ai_review_materials import prepare_request
        legacy_request = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"],
        )
        legacy_request.pop("response_schema", None)
        payload = _review_response(legacy_request, generated_answer="42",
                                   generated_solution="因为 6×7=42")
        _legacy_review_cache(session, job, target, payload=payload)
        session.commit()

        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert record["status"] == "passed"
        assert "result" not in record
        assert row.answer_text == "42" and row.solution_text == "因为 6×7=42"
        assert current_ai_review_passed(row, job) is True
        assert "result" not in (serialize_ai_review(record) or {})
