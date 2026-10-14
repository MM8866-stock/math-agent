"""逐题 AI 审核响应契约的纯单元验收：身份、图片覆盖、空字段补写规则与失败关闭。

不连接数据库、不调用模型。补空规则按设计最终口径：
- PDF 明确 not_selected 属漏选，必须人工；state=selected 但实际图片未送达也不能补；
- PDF unknown/source_absent 且 *_in_source 非 True 时可补；
- 组卷网学生版 not_selected 表示用户选择无答案版本，可独立生成并标记 AI；
- 组卷网解析版 selected 的合并材料缺解析、已有答案无误时可只补解析。
"""

from __future__ import annotations

import json

import pytest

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
        "figure_assets": [],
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
            "question_type": "subjective",
            "stem_text": "题干",
            "options_json": None,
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
