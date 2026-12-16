"""逐题 AI 审核响应契约的纯单元验收：身份、图片覆盖、空字段补写规则与失败关闭。

不连接数据库、不调用模型。补空规则按设计最终口径：
- PDF 明确 not_selected 属漏选，必须人工；state=selected 但实际图片未送达也不能补；
- PDF unknown/source_absent 且 *_in_source 非 True 时可补；
- 组卷网学生版 not_selected 表示用户选择无答案版本，可独立生成并标记 AI；
- 组卷网解析版 selected 的合并材料缺解析、已有答案无误时可只补解析。
"""

from __future__ import annotations

from copy import deepcopy
import json
from types import SimpleNamespace
import uuid

import httpx
import pytest

from app.services.imports import ai_review
from app.services.imports.ai_review_compact import (
    COMPACT_SCHEMA,
    serialize_compact_result,
)
from app.services.imports.ai_review_contract import (
    CHECK_NAMES,
    SCHEMA,
    Decision,
    ReviewFailure,
    evaluate_response,
    parse_response,
    private_raw_result,
    public_model,
)
from app.services.questions.content_provenance import serialize_ai_review
from app.services.settings.model_providers import (
    ModelProviderHttpGateway,
    _apply_thinking_level,
    _parse_chat_sse_stream,
)

INPUT_HASH = "a" * 64
BUNDLE_HASH = "b" * 64
PDF_CONTEXT = {"pipeline_version": "mineru-region-v1", "source_edition": None}
ZJW_STUDENT = {"pipeline_version": "zjw-question-llm-v1", "source_edition": "student"}
ZJW_ANNOTATED = {"pipeline_version": "zjw-question-llm-v1", "source_edition": "annotated"}


def _part(part_id: str, role: str) -> dict:
    return {"part_id": part_id, "role": role, "page_no": 1, "rect": [0, 0, 10, 10],
            "image_sha256": "c" * 64, "kind": "question_render"}


def _request(
    *,
    candidate_id: str = "cand-1",
    answer_text: str | None = None,
    solution_text: str | None = None,
    answer_state: str | None = "source_absent",
    solution_state: str | None = "source_absent",
    answer_in_source: bool | None = None,
    solution_in_source: bool | None = None,
    question_type: str = "subjective",
    options_json: object = None,
    figure_assets: list | None = None,
    parts: tuple[tuple[str, str], ...] = (("stem", "question"),),
    context: dict | None = None,
    source_type: str | None = None,
) -> dict:
    """构造与 prepare_request 同形状的纯值请求；图片 ID 为 ``part:<part_id>``。"""

    context = dict(context if context is not None else PDF_CONTEXT)
    bundle = {
        "question_key": "q0001",
        "question_no": "1",
        "bundle_hash": BUNDLE_HASH,
        "answer_state": answer_state,
        "solution_state": solution_state,
        "answer_in_source": answer_in_source,
        "solution_in_source": solution_in_source,
        "problems": [],
        "parts": [_part(part_id, role) for part_id, role in parts],
        "figure_assets": list(figure_assets or []),
    }
    if source_type is not None:
        bundle["source_type"] = source_type
    return {
        "schema": SCHEMA,
        "job_id": "job-1",
        "candidate_id": candidate_id,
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
        "source_context": context,
        "content_provenance": {},
        "bundle": bundle,
        "images": [
            {"image_id": f"part:{part_id}", "role": role, "sha256": "c" * 64,
             "mime_type": "image/png", "data": b"\x89PNG\r\n\x1a\n"}
            for part_id, role in parts
        ],
        "model": public_model({"binding_id": "b1", "config_version": 1, "model_name": "m",
                               "provider_id": "p1", "provider_version": 1,
                               "process_policy_version": 1}),
    }


def _checks(*, status: str = "passed", image_ids: tuple[str, ...] = ("part:stem",),
            overrides: dict | None = None) -> dict:
    checks = {
        name: {"status": status, "evidence": f"{name} 已核对", "image_ids": list(image_ids)}
        for name in CHECK_NAMES
    }
    if overrides:
        checks.update(overrides)
    return checks


def _response(request: dict, **overrides) -> dict:
    payload = {
        "schema": SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "status": "passed",
        "checks": _checks(image_ids=tuple(image["image_id"] for image in request["images"])),
        "source_answer": "absent",
        "source_solution": "absent",
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "generated_answer": None,
        "generated_solution": None,
        "issues": [],
    }
    payload.update(overrides)
    return payload


def _codes(decision: Decision) -> set[str]:
    return {issue["code"] for issue in decision.issues}


# ---------------------------------------------------------------- 正常路径


def test_pdf_source_absent_fills_answer_and_solution():
    """PDF 材料确认不含答案与解析时，逐项检查通过即可补空并给出 AI 原文。"""

    request = _request()
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="因为 6×7=42"), request, blockers=[]
    )
    assert decision.status == "passed" and decision.issues == []
    assert decision.additions == {"answer_text": "42", "solution_text": "因为 6×7=42"}
    assert set(decision.checks) == set(CHECK_NAMES)


def test_existing_answer_is_preserved_and_solution_can_be_filled():
    """已有非空答案逐字保留；只要材料确认无解析，仍可补解析。"""

    request = _request(
        answer_text="42", parts=(("stem", "question"), ("answer", "answer")),
        answer_state="selected", solution_state="source_absent",
    )
    decision = evaluate_response(
        _response(request, source_answer="present", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "passed"
    assert decision.additions == {"solution_text": "推导"}


def test_existing_answer_with_generated_replacement_needs_review():
    """已有答案时返回 generated_answer 属覆盖企图，只转人工且不写回。"""

    request = _request(
        answer_text="42", parts=(("stem", "question"), ("answer", "answer")),
        answer_state="selected", solution_state="source_absent",
    )
    decision = evaluate_response(
        _response(request, source_answer="present", generated_answer="43"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert "ai_review_existing_answer" in _codes(decision)


def test_existing_answer_but_null_generated_solution_must_go_human():
    """已有答案、缺解析，模型却回传 generated_solution=null：不得通过。

    这是真实模型烟测里出现的形态（10 项 checks 全 passed、source_solution=absent、
    generated_solution=null）。逐字段补全义务要求必须补出非空解析，补不出就转人工，
    不能因为「已有答案」就跳过缺失解析而仍宣称 passed。
    """

    request = _request(
        answer_text="42", solution_text=None,
        parts=(("stem", "question"), ("answer", "answer")),
        answer_state="selected", solution_state="source_absent",
    )
    decision = evaluate_response(
        _response(request, source_answer="present", generated_solution=None),
        request, blockers=[],
    )
    assert decision.status == "needs_review", "缺解析却返回 null 不能算通过"
    assert decision.additions == {}
    assert "ai_review_missing_solution" in _codes(decision)
    # 已有答案不产生任何覆盖企图，问题只落在缺失的解析字段上。
    assert "ai_review_existing_answer" not in _codes(decision)


def test_existing_answer_with_solution_generated_is_the_required_shape():
    """同一场景下正确形态：generated_answer=null、generated_solution 非空且通过。"""

    request = _request(
        answer_text="42", solution_text=None,
        parts=(("stem", "question"), ("answer", "answer")),
        answer_state="selected", solution_state="source_absent",
    )
    decision = evaluate_response(
        _response(request, source_answer="present", generated_answer=None,
                  generated_solution="因为 6×7=42"),
        request, blockers=[],
    )
    assert decision.status == "passed"
    assert decision.additions == {"solution_text": "因为 6×7=42"}


def test_blank_existing_answer_is_not_treated_as_present():
    """空白答案等于缺失，不能因非 None 就当成已有内容。"""

    request = _request(answer_text="   ")
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "passed"
    assert decision.additions == {"answer_text": "42", "solution_text": "推导"}


# ------------------------------------------------------- 不能补写的失败关闭


def test_pdf_not_selected_is_explicit_exclusion_and_must_go_human():
    """PDF 材料存在但未选未送审（not_selected）是漏选，禁止自动补写。"""

    request = _request(answer_state="not_selected", solution_state="not_selected")
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert _codes(decision) >= {
        "ai_review_answer_source_unconfirmed", "ai_review_solution_source_unconfirmed",
    }


def test_pdf_selected_state_without_delivered_part_cannot_fill():
    """state=selected 表示材料里存在该字段，但实际图片没送达时不能补写。"""

    request = _request(answer_state="selected", solution_state="selected")
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}


def test_pdf_in_source_without_delivered_part_cannot_fill():
    """材料标记该字段本就在原图中、但未实际送审时，不能凭模型推断补写。"""

    request = _request(answer_in_source=True, solution_in_source=True)
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}


def test_pdf_selected_with_delivered_part_can_fill_missing_solution_only():
    """合并材料 selected 且图片确实送达时，缺的那一项可以补，已有答案不动。"""

    request = _request(
        answer_text="42", parts=(("stem", "question"), ("merged", "answer_solution")),
        answer_state="selected", solution_state="selected",
    )
    decision = evaluate_response(
        _response(request, source_answer="present", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "passed"
    assert decision.additions == {"solution_text": "推导"}


def test_zjw_student_without_answer_parts_can_generate():
    """组卷网学生版按用户所选版本送审，完整题目无答案时可独立生成。"""

    request = _request(
        context=ZJW_STUDENT, source_type="zjw_question",
        answer_state="not_selected", solution_state="not_selected",
    )
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "passed"
    assert decision.additions == {"answer_text": "42", "solution_text": "推导"}


def test_zjw_student_with_answer_part_present_cannot_generate():
    """学生版若实际送了答案图，说明用户并非选择无答案版本，不能自动补。"""

    request = _request(
        context=ZJW_STUDENT, source_type="zjw_question",
        parts=(("stem", "question"), ("answer", "answer_solution")),
        answer_state="selected", solution_state="selected",
    )
    decision = evaluate_response(
        _response(request, generated_answer="42"), request, blockers=[]
    )
    assert decision.status == "needs_review" and "answer_text" not in decision.additions


def test_zjw_annotated_merged_part_allows_solution_only():
    """解析版合并 answer_solution 图已送审时，selected 不代表一定有解析，可只补解析。"""

    request = _request(
        answer_text="42", context=ZJW_ANNOTATED, source_type="zjw_question",
        parts=(("stem", "question"), ("merged", "answer_solution")),
        answer_state="selected", solution_state="selected",
    )
    decision = evaluate_response(
        _response(request, source_answer="present", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "passed"
    assert decision.additions == {"solution_text": "推导"}


def test_zjw_annotated_not_selected_cannot_generate():
    """解析版未选择答案区（not_selected）属漏选，不能补。"""

    request = _request(
        context=ZJW_ANNOTATED, source_type="zjw_question",
        answer_state="not_selected", solution_state="not_selected",
    )
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}


def test_unknown_pipeline_context_cannot_generate():
    """来源流水线未知时不得猜测版本边界，一律人工。"""

    request = _request(context={"pipeline_version": None, "source_edition": None})
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}


def test_source_present_but_candidate_empty_is_missed_recognition():
    """模型报原图含答案而候选为空是主识别遗漏，不能生成掩盖。"""

    request = _request()
    decision = evaluate_response(
        _response(request, source_answer="present", generated_answer="42"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert "ai_review_missing_source_answer" in _codes(decision)


def test_uncertain_source_never_fills():
    """存在性不确定一律转人工。"""

    request = _request()
    decision = evaluate_response(
        _response(request, source_answer="uncertain", generated_answer="42"), request, blockers=[]
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert "ai_review_answer_uncertain" in _codes(decision)


def test_absent_without_generated_content_needs_review():
    """材料确认没有答案时也必须给出经过核对的生成内容，不能留空通过。"""

    request = _request()
    decision = evaluate_response(_response(request), request, blockers=[])
    assert decision.status == "needs_review" and decision.additions == {}
    assert _codes(decision) >= {"ai_review_missing_answer", "ai_review_missing_solution"}


@pytest.mark.parametrize(
    "name", ["question_completeness", "figure_correspondence", "solvable", "solution_consistency"]
)
def test_any_unpassed_check_blocks_publish(name):
    """十项检查里任何一项非 passed 都不能通过，即使 status 自称 passed。"""

    request = _request()
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导",
                  checks=_checks(overrides={
                      name: {"status": "uncertain", "evidence": "无法确认", "image_ids": ["part:stem"]},
                  })),
        request, blockers=[],
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert f"ai_review_{name}" in _codes(decision)


def test_structural_blockers_keep_candidate_in_human_queue():
    """候选自带的结构/素材硬门禁不能被模型结论绕过。"""

    request = _request()
    decision = evaluate_response(
        _response(request, generated_answer="42", generated_solution="推导"), request, blockers=["missing_stem"],
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert "ai_review_structural_gate" in _codes(decision)


def test_model_needs_review_status_is_respected():
    """模型自己给出 needs_review 时不能凭 checks 全通过翻成 passed。"""

    request = _request()
    decision = evaluate_response(
        _response(request, status="needs_review", generated_answer="42", generated_solution="推导"),
        request, blockers=[],
    )
    assert decision.status == "needs_review" and decision.additions == {}
    assert "ai_review_needs_review" in _codes(decision)


# --------------------------------------------------------------- 身份与图片


@pytest.mark.parametrize(
    "field,value",
    [("candidate_id", "other"), ("bundle_hash", "d" * 64), ("input_content_hash", "e" * 64)],
)
def test_identity_mismatch_is_rejected(field, value):
    """结果必须绑定本次候选、材料与输入内容，任一不符即拒绝。"""

    request = _request()
    with pytest.raises(ReviewFailure) as error:
        evaluate_response(_response(request, **{field: value}), request, blockers=[])
    assert error.value.code == "ai_review_identity_mismatch"


def test_missing_or_extra_image_is_rejected():
    """漏看或多报来源图片都不能通过。"""

    request = _request(parts=(("stem", "question"), ("answer", "answer")))
    with pytest.raises(ReviewFailure) as error:
        evaluate_response(_response(request, inspected_image_ids=["part:stem"]), request, blockers=[])
    assert error.value.code == "ai_review_image_coverage"
    with pytest.raises(ReviewFailure):
        evaluate_response(
            _response(request, inspected_image_ids=["part:stem", "part:answer", "part:ghost"]),
            request, blockers=[],
        )


def test_unknown_image_reference_in_checks_is_rejected():
    """检查证据只能引用本次真实图片 ID。"""

    request = _request()
    with pytest.raises(ReviewFailure) as error:
        evaluate_response(
            _response(request, checks=_checks(overrides={
                "transcription": {"status": "passed", "evidence": "x", "image_ids": ["part:ghost"]},
            })),
            request, blockers=[],
        )
    assert error.value.code == "ai_review_image_coverage"


def test_checks_must_collectively_cover_every_image():
    """全部检查引用的图片并集必须覆盖来源图片。"""

    request = _request(parts=(("stem", "question"), ("answer", "answer")))
    with pytest.raises(ReviewFailure) as error:
        evaluate_response(_response(request, checks=_checks(image_ids=("part:stem",))), request, blockers=[])
    assert error.value.code == "ai_review_image_coverage"


def test_no_source_images_is_rejected():
    """没有任何来源图片时不能给出“已核对”结论。"""

    request = _request()
    request["images"] = []
    response = _response(request, inspected_image_ids=["part:stem"])
    # 契约要求 inspected_image_ids 非空，空图片集在解析阶段即被拒绝，不会走到覆盖检查。
    with pytest.raises(ReviewFailure) as error:
        evaluate_response(response, request, blockers=[])
    assert error.value.code in {"ai_review_image_coverage", "ai_review_invalid_response"}


# --------------------------------------------------------------- 畸形响应


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "{}",
        json.dumps({"schema": SCHEMA}),
        "[]",
        '{"a":1,"a":2}',
        json.dumps({**_response(_request()), "extra": 1}),
    ],
)
def test_malformed_responses_are_rejected_without_leaking(raw):
    """畸形、缺字段、重复键与多余字段都失败关闭，且不泄露原文。"""

    request = _request()
    with pytest.raises(ReviewFailure) as error:
        evaluate_response(raw, request, blockers=[])
    assert error.value.code == "ai_review_invalid_response"
    assert "Traceback" not in error.value.message


def test_non_finite_and_oversized_responses_are_rejected():
    """NaN/Infinity 与超长响应都按无效处理，不进入解析。"""

    request = _request()
    with pytest.raises(ReviewFailure):
        parse_response('{"status": NaN}')
    with pytest.raises(ReviewFailure):
        parse_response("x" * 300_000)
    with pytest.raises(ReviewFailure):
        evaluate_response({"status": "passed", "blob": "y" * 300_000}, request, blockers=[])


def test_blank_evidence_and_blank_issue_message_are_rejected():
    """空证据与空问题说明不算证据。"""

    request = _request()
    with pytest.raises(ReviewFailure):
        parse_response(_response(request, checks=_checks(overrides={
            "transcription": {"status": "passed", "evidence": "   ", "image_ids": ["part:stem"]},
        })))
    with pytest.raises(ReviewFailure):
        parse_response(_response(request, issues=[{"code": "x", "message": "  "}]))


def test_missing_check_field_is_rejected():
    """少一项检查即视为未完整核对。"""

    checks = _checks()
    checks.pop("answer_correctness")
    with pytest.raises(ReviewFailure):
        parse_response(_response(_request(), checks=checks))


def test_private_raw_result_is_bounded_and_keeps_original_untouched():
    """私有原文只做有界快照，不因超长写坏调用方对象。"""

    payload = {"schema": SCHEMA, "blob": "y" * 300_000}
    bounded = private_raw_result(payload)
    assert bounded == {"truncated": True, "text": json.dumps(payload, ensure_ascii=False)[:256_000]}
    assert payload["blob"] == "y" * 300_000
    assert private_raw_result("ok") == "ok"


def test_public_model_projection_excludes_credentials():
    """公开模型投影只含约定标识，不带凭证或地址。"""

    projected = public_model({
        "binding_id": "b1", "config_version": 2, "model_name": "m", "provider_id": "p",
        "provider_version": 3, "process_policy_version": 4,
        "api_key": "secret", "api_url": "https://example.invalid", "purpose": "question_extract_vision",
    })
    assert projected == {
        "purpose": "question_review", "binding_id": "b1", "config_version": 2,
        "model_name": "m", "provider_id": "p", "provider_version": 3, "process_policy_version": 4,
    }


# --------------------------------------------------------- compact-v2 契约与门禁


def _compact_evidence(request: dict) -> dict:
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


def _evaluate_compact(payload: dict, request: dict, blockers: list[str] | None = None):
    return evaluate_response(payload, request, blockers=blockers or [])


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
    decision = _evaluate_compact(payload, request)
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
    decision = _evaluate_compact(_response_all_present(request), request)
    assert decision.status == "passed" and decision.additions == {"solution_text": "推导"}
    assert decision.result["generated_content"]["answer_text"] is None


def test_absent_source_with_generation_still_respects_generation_allowed():
    """无图/未选入/未送达时，即使模型声称 absent 并生成也不能补写。"""

    request = _request(answer_state="selected", solution_state="selected")
    try:
        decision = _evaluate_compact(_compact(request), request)
    except ReviewFailure as error:
        # 契约允许格式拒绝或补阻断：未送审材料上的生成请求必须失败关闭。
        assert error.code == "ai_review_invalid_response"
    else:
        assert decision.status == "needs_review" and decision.additions == {}
        assert _codes(decision) >= {
            "ai_review_answer_source_unconfirmed", "ai_review_solution_source_unconfirmed",
        }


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
            "evidence": _compact_evidence(request),
        }],
        source_conflicts=[{
            "field": "bundle.answer_state", "declared": "source_absent", "observed": "present",
            "evidence": _compact_evidence(request),
        }],
        generated_content={"answer_text": None, "solution_text": None},
    )
    decision = _evaluate_compact(payload, request)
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
        _evaluate_compact(payload, request)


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
        _evaluate_compact(payload, request)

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
        _evaluate_compact(generated_payload, empty_request)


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
        _evaluate_compact(payload, request)


def test_not_applicable_options_and_figures_require_absent_material():
    """选择题/确有配图时，选项或配图的 not_applicable 属跳过核对。"""

    choice = _request(question_type="choice", options_json=["A", "B"])
    with pytest.raises(ReviewFailure):
        _evaluate_compact(_compact(choice), choice)

    figure_request = _request(figure_assets=[{
        "figure_id": "fig-1", "source_part_id": "stem", "page_no": 1,
        "rect": [0, 0, 1, 1], "sha256": "d" * 64, "kind": "question_figure",
    }])
    payload = _compact(figure_request)
    payload["content_checks"]["figure_correspondence"] = "not_applicable"
    with pytest.raises(ReviewFailure):
        _evaluate_compact(payload, figure_request)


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
        _evaluate_compact(payload, request)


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
            "reason": "原图已有答案", "evidence": _compact_evidence(request),
        }],
    )
    with pytest.raises(ReviewFailure):
        _evaluate_compact(payload, request)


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
        _evaluate_compact(payload, request)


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
            "evidence": _compact_evidence(request),
        }],
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate_compact(payload, request)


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
        _evaluate_compact(payload, request)

    source_payload = _response_all_present(
        request, source_content={"answer": "uncertain", "solution": "absent"}
    )
    with pytest.raises(ReviewFailure):
        _evaluate_compact(source_payload, request)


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
                "message": "答案或解析存在数学问题", "evidence": _compact_evidence(request),
            }],
        )
        decision = _evaluate_compact(payload, request)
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
            "reason": "归位", "evidence": _compact_evidence(request),
        }],
        generated_content={"answer_text": None, "solution_text": None},
    )
    with pytest.raises(ReviewFailure):
        _evaluate_compact(payload, request)


@pytest.mark.parametrize(
    "field,value",
    [("candidate_id", "other"), ("bundle_hash", "d" * 64), ("input_content_hash", "e" * 64)],
)
def test_compact_identity_mismatch_is_rejected(field, value):
    request = _request()
    with pytest.raises(ReviewFailure) as error:
        _evaluate_compact(_compact(request, **{field: value}), request)
    assert error.value.code == "ai_review_identity_mismatch"


def test_missing_duplicate_or_forged_images_are_rejected():
    """漏图、重复、伪造图片 ID 都按原严格覆盖规则拒绝。"""

    request = _request(parts=(("stem", "question"), ("answer", "answer")))
    with pytest.raises(ReviewFailure) as error:
        _evaluate_compact(_compact(request, inspected_image_ids=["part:stem"]), request)
    assert error.value.code == "ai_review_image_coverage"
    with pytest.raises(ReviewFailure):
        _evaluate_compact(_compact(request, inspected_image_ids=["part:stem", "part:stem"]), request)
    with pytest.raises(ReviewFailure):
        _evaluate_compact(_compact(request, inspected_image_ids=["part:stem", "part:ghost"]), request)
    bad_evidence = _compact(request)
    bad_evidence["issues"] = [{
        "code": "x", "field": "answer_text", "certainty": "confirmed", "message": "疑问",
        "evidence": {"image_ids": ["part:ghost"], "observation": "伪造"},
    }]
    with pytest.raises(ReviewFailure):
        _evaluate_compact(bad_evidence, request)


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
    legacy_v1 = _response(request, generated_answer="42", generated_solution="推导")
    marked = {**request, "response_schema": COMPACT_SCHEMA}
    with pytest.raises(ReviewFailure):
        evaluate_response(legacy_v1, marked, blockers=[])
    # 历史记录没有 marker，仍按原 v1 契约验证（旧缓存兼容，不因本次简化作废）。
    legacy_decision = evaluate_response(legacy_v1, request, blockers=[])
    assert legacy_decision.status == "passed"
    assert legacy_decision.result is None


def test_serialize_compact_result_whitelists_seven_groups_and_scrubs_private_keys():
    request = _request()
    result = _evaluate_compact(_compact(request), request).result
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
    decision = _evaluate_compact(_compact(request), request)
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


def _legacy_review_cache(session, job, candidate, *, payload: dict) -> dict:
    """按基线 cd8cb74f 的 `_save` 形状构造历史缓存，只用于重放验收。

    当前 `_save` 已禁止新生成；这里不调用它，也不调用 run，只把「当年已保存的
    record + 已写内容 + 生成来源」按历史真值构造出来，验证 `current_ai_review_passed`
    仍能重放，而不是要求产品放回生成。
    """

    from datetime import datetime, timezone

    from app.services.imports import ai_review as review_module
    from app.services.imports.ai_review_contract import SCHEMA as REVIEW_SCHEMA, canonical_hash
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
            "generated_at": stamp, "review_schema": REVIEW_SCHEMA,
        }
    candidate.content_fingerprint = question_fingerprint({**original, **decision.additions})
    candidate.embedding_status = "stale"
    session.flush()

    content_hash = content_hash_of(candidate)
    evidence = dict(candidate.split_evidence)
    record = {
        "schema": REVIEW_SCHEMA, "status": decision.status, "issues": decision.issues,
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


# ------------------------------------------------------- 出站网关、SSE 与思考参数回归


class _PublicResolver:
    async def resolve(self, hostname: str, port: int = 443) -> list[str]:
        return ["1.1.1.1"]


@pytest.mark.asyncio
async def test_p1_generic_https_non_reasoning_endpoint_stays_non_streaming():
    """P1-3: 普通 HTTPS OpenAI 兼容端点不因 HTTPS 被强制切流式或注入 stream_options。"""
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = {
            "id": "chatcmpl-plain",
            "model": "custom-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"ok":true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        }
        return httpx.Response(200, json=body)

    gateway = ModelProviderHttpGateway(resolver=_PublicResolver(), transport=httpx.MockTransport(respond))
    result = await gateway.chat(
        api_url="https://api.custom-vendor.example/v1",
        api_key="k",
        model="custom-model",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=2048,
    )
    assert seen[0]["stream"] is False
    assert "stream_options" not in seen[0]
    assert result["choices"][0]["message"]["content"] == '{"ok":true}'


def test_p2_sse_parser_rejects_error_events_and_incomplete_streams():
    """P2-4: SSE 聚合器必须拦截流内 error 事件及缺失结束标记的半截流。"""
    errored_after_content = (
        'data: {"id":"c1","model":"m","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":null}]}\n\n'
        'event: error\n'
        'data: {"message":"upstream aborted"}\n\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="sse_stream_error"):
        _parse_chat_sse_stream(errored_after_content, "m")

    json_error_chunk = (
        'data: {"id":"c1","model":"m","choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
        'data: {"error":{"message":"rate limit"}}\n\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="sse_stream_error"):
        _parse_chat_sse_stream(json_error_chunk, "m")

    truncated_no_done = (
        'data: {"id":"c1","model":"m","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":null}]}\n\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="incomplete_sse_stream"):
        _parse_chat_sse_stream(truncated_no_done, "m")

    # 流错误和断流按外部传输失败退避重试。
    assert ai_review._call_failure(ValueError("sse_stream_error")).code == "ai_review_call_failed"
    assert ai_review._call_failure(ValueError("incomplete_sse_stream")).code == "ai_review_call_failed"


@pytest.mark.parametrize("envelope,expected", [
    ({"error": {"message": "private provider error"}}, "ai_review_call_failed"),
    ({"status": "failed"}, "ai_review_call_failed"),
    ({"choices": [{"finish_reason": "failed"}]}, "ai_review_call_failed"),
    ({"choices": [{"finish_reason": "length"}]}, "ai_review_invalid_response"),
])
def test_review_gateway_distinguishes_provider_failure_and_model_truncation(monkeypatch, envelope, expected):
    async def chat(**_kwargs):
        return envelope

    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    run = SimpleNamespace(job_id=uuid.uuid4(), binding={"request_parameters": {"timeout_seconds": 5}})
    model = SimpleNamespace(api_url="https://example.invalid", api_key="key", model_name="review", temperature=0,
                            top_p=1, max_output_tokens=1000, api_path="/chat/completions", api_style="chat_completions",
                            custom_headers={}, default_thinking_level=None, provider_id=uuid.uuid4(),
                            binding_id=uuid.uuid4(), revision_id=uuid.uuid4())
    with pytest.raises(ai_review.ReviewFailure) as exc:
        ai_review._network_review(run, model, {"messages": []}, uuid.uuid4())
    assert exc.value.code == expected
    assert "private provider error" not in exc.value.message


def test_review_gateway_folds_system_instructions_into_user_message_without_mutating_request(monkeypatch):
    """验证 AI 审核出站时把 system 规范折叠进首条 user 消息且不篡改原 request。"""
    seen_messages = []

    async def chat(**kwargs):
        seen_messages.append(kwargs["messages"])
        return {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}

    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    run = SimpleNamespace(job_id=uuid.uuid4(), binding={"request_parameters": {"timeout_seconds": 5}})
    model = SimpleNamespace(api_url="https://example.invalid", api_key="key", model_name="review", temperature=0,
                            top_p=1, max_output_tokens=1000, api_path="/chat/completions", api_style="chat_completions",
                            custom_headers={}, default_thinking_level=None, provider_id=uuid.uuid4(),
                            binding_id=uuid.uuid4(), revision_id=uuid.uuid4())
    request = {
        "messages": [
            {"role": "system", "content": "STRICT SCHEMA RULES"},
            {"role": "user", "content": [{"type": "text", "text": "QUESTION JSON"}]},
        ]
    }
    ai_review._network_review(run, model, request, uuid.uuid4())
    assert len(seen_messages) == 1
    sent = seen_messages[0]
    assert len(sent) == 1 and sent[0]["role"] == "user"
    assert sent[0]["content"] == [
        {"type": "text", "text": "STRICT SCHEMA RULES"},
        {"type": "text", "text": "QUESTION JSON"},
    ]
    assert request["messages"][0]["role"] == "system"
    assert len(request["messages"][1]["content"]) == 1


def test_p2_gemini_explicit_off_sets_thinking_budget_zero():
    """P2: Gemini Flash 保留已保存的默认 off；Gemini Pro 跳过默认 off、显式 off 抛不可重试 BusinessError。"""
    from app.utils.errors import BusinessError

    # 1. Gemini 2.5 Pro 自动填充的默认 off（非显式覆盖）不注入 thinkingBudget=0。
    pro_default: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(
        pro_default, "google_generative_ai", "off",
        supports_reasoning=True, explicit_override=False, model="gemini-2.5-pro",
    )
    assert "thinkingConfig" not in pro_default["generationConfig"]

    # 2. Gemini 2.5 Flash 已保存的默认 off（supports_reasoning=True, 跟随默认）保留 thinkingBudget=0。
    flash_default: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(
        flash_default, "google_generative_ai", "off",
        supports_reasoning=True, explicit_override=False, model="gemini-2.5-flash",
    )
    assert flash_default["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    # 3. 用户显式覆盖 off + Gemini 2.5 Flash -> 下发 thinkingBudget=0。
    flash_explicit: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(
        flash_explicit, "google_generative_ai", "off", explicit_override=True, model="gemini-2.5-flash",
    )
    assert flash_explicit["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    # 4. 用户显式覆盖 off + Gemini 2.5 Pro -> 显式抛不可重试 BusinessError。
    pro_explicit: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    with pytest.raises(BusinessError):
        _apply_thinking_level(
            pro_explicit, "google_generative_ai", "off", explicit_override=True, model="gemini-2.5-pro",
        )


def test_p2_dashscope_regional_maas_endpoint_enables_streaming():
    """P2: 阿里云 Model Studio 官方区域端点（如新加坡 maas.aliyuncs.com）保留流式，但不顺带注入 enable_thinking=False。"""
    from app.services.settings.model_providers import _should_stream_chat

    sg_target = SimpleNamespace(hostname="dashscope.ap-southeast-1.maas.aliyuncs.com")
    assert _should_stream_chat("chat_completions", sg_target, supports_reasoning=True) is True
    assert _should_stream_chat("chat_completions", SimpleNamespace(hostname="api.unknown.example"), supports_reasoning=False) is False
    sg_payload: dict[str, object] = {"model": "qwen3.7-plus"}
    _apply_thinking_level(
        sg_payload, "chat_completions", "off",
        hostname="dashscope.ap-southeast-1.maas.aliyuncs.com", supports_reasoning=False,
    )
    assert "enable_thinking" not in sg_payload
