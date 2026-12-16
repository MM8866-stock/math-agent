"""transcription-v4 纯合同回归：确定修正应用、伪造成本、证据与历史兼容。

不连库、不出站；只构造真实请求形状的纯值对象，校验服务端公开结果。
真实保存/重放/并发保护由 ``test_transcription_v6_persistence.py`` 覆盖。
"""

from __future__ import annotations

import copy
import json

import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_transcription import (
    SYSTEM_PROMPT as TRANSCRIPTION_V3_SYSTEM_PROMPT,
    TRANSCRIPTION_SCHEMA,
    serialize_transcription_result,
)
from app.services.imports.ai_review_transcription_v4 import (
    TRANSCRIPTION_V4_CHECK_NAMES,
    TRANSCRIPTION_V4_SCHEMA,
)
from app.services.questions.content_provenance import serialize_ai_review

IMAGE = {"image_id": "part:p1", "role": "question", "mime_type": "image/png"}
MODEL = {
    "purpose": "question_review",
    "binding_id": "0f0f0f0f-0000-0000-0000-000000000001",
    "config_version": 9001,
    "model_name": "test/question_review",
    "provider_id": "0f0f0f0f-0000-0000-0000-000000000002",
    "provider_version": 1,
    "process_policy_version": 1,
}


def _request(**candidate_overrides) -> dict:
    candidate = {
        "question_type": "free",
        "stem_text": "求 $x$ 的值。",
        "options_json": None,
        "answer_text": None,
        "solution_text": None,
        "notes_text": None,
        "formulas": None,
        "figures": None,
    }
    candidate.update(candidate_overrides)
    return {
        "schema": "question-ai-review-v1",
        "response_schema": TRANSCRIPTION_V4_SCHEMA,
        "job_id": "0f0f0f0f-0000-0000-0000-000000000003",
        "candidate_id": "0f0f0f0f-0000-0000-0000-000000000004",
        "question_key": "q0001",
        "bundle_hash": "a" * 64,
        "input_content_hash": "b" * 64,
        "candidate": candidate,
        "source_context": {"pipeline_version": "mineru-region-v1", "source_edition": "annotated"},
        "content_provenance": {},
        "bundle": {"answer_state": "unknown", "solution_state": "unknown", "figure_assets": []},
        "images": [dict(IMAGE)],
        "model": dict(MODEL),
    }


def _evidence(image_id: str = "part:p1", observation: str = "原图右上角印有答案 C") -> dict:
    return {"image_ids": [image_id], "observation": observation}


def _v4(request: dict, **overrides) -> dict:
    payload = {
        "schema_version": TRANSCRIPTION_V4_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
        },
        "source_content": {"answer": "absent", "solution": "absent", "notes": "absent"},
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "not_applicable",
            "solution_text": "not_applicable",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
    }
    payload.update(copy.deepcopy(overrides))
    return payload


def _evaluate(payload: dict, request: dict, *, blockers: list[str] | None = None):
    return evaluate_response(payload, request, blockers=list(blockers or []))


def _missing_answer_payload(request: dict, *, certainty: str = "confirmed") -> dict:
    return _v4(
        request,
        source_content={"answer": "present", "solution": "absent", "notes": "absent"},
        field_checks={
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "missing",
            "solution_text": "not_applicable",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "not_applicable",
        },
        corrections=[{
            "field": "answer_text",
            "value": "C",
            "source": "original",
            "certainty": certainty,
            "reason": "原图下方印有【答案】C，候选为空",
            "evidence": _evidence(),
        }],
    )


# ------------------------------------------------------------ 正常路径/空通过


def test_absent_fields_pass_without_corrections_or_generation():
    """原图无答案解析备注、候选空：全 passed，无 applied_corrections，不改候选。"""

    request = _request()
    decision = _evaluate(_v4(request), request)

    assert decision.status == "passed"
    assert decision.issues == []
    assert decision.additions == {}
    assert decision.corrections == {}
    assert decision.result["applied_corrections"] == []
    assert decision.result["schema_version"] == TRANSCRIPTION_V4_SCHEMA
    assert set(decision.checks) == set(TRANSCRIPTION_V4_CHECK_NAMES)
    assert "answer_correctness" not in decision.checks
    assert request["candidate"]["answer_text"] is None
    dumped = json.dumps(decision.result, ensure_ascii=False)
    assert "generated_content" not in dumped and "ai_generated" not in dumped


def test_confirmed_correction_is_applied_with_before_after_and_public_model():
    """确定转录修正写入 Decision.corrections 与服务端 applied_corrections 审计。"""

    request = _request()
    decision = _evaluate(_missing_answer_payload(request), request)

    assert decision.status == "passed"
    assert decision.corrections == {"answer_text": "C"}
    assert decision.additions == {}
    [applied] = decision.result["applied_corrections"]
    assert applied["field"] == "answer_text"
    assert applied["before"] is None
    assert applied["after"] == "C"
    assert applied["source"] == "original"
    assert applied["reason"] and applied["evidence"]["image_ids"] == ["part:p1"]
    assert applied["model"] == MODEL
    assert decision.checks["answer_presence"]["status"] == "passed"


def test_notes_are_separated_from_solution_and_applied_independently():
    """解析正文里的原文备注被移到 notes_text，解析正文保留，二者独立审计。"""

    request = _request(solution_text="因为 $x=1$。\n【备注】本题仅供培优班使用。")
    payload = _v4(
        request,
        source_content={"answer": "absent", "solution": "present", "notes": "present"},
        field_checks={
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "not_applicable",
            "solution_text": "misplaced",
            "figures": "not_applicable",
            "notes_text": "missing",
            "formulas": "not_applicable",
        },
        corrections=[
            {
                "field": "solution_text",
                "value": "因为 $x=1$。",
                "source": "original",
                "certainty": "confirmed",
                "reason": "备注不属于解析正文",
                "evidence": _evidence(observation="原图解析末尾只有一句推导"),
            },
            {
                "field": "notes_text",
                "value": "【备注】本题仅供培优班使用。",
                "source": "original",
                "certainty": "confirmed",
                "reason": "原图【备注】原文独立存在",
                "evidence": _evidence(observation="原图底部标注【备注】"),
            },
        ],
    )
    decision = _evaluate(payload, request)

    assert decision.status == "passed", decision.issues
    assert decision.corrections == {
        "solution_text": "因为 $x=1$。",
        "notes_text": "【备注】本题仅供培优班使用。",
    }
    applied = {item["field"]: item for item in decision.result["applied_corrections"]}
    assert set(applied) == {"solution_text", "notes_text"}
    assert applied["solution_text"]["before"].startswith("因为 $x=1$。")
    assert "备注" not in applied["solution_text"]["after"]
    assert decision.checks["notes_presence"]["status"] == "passed"


def test_source_math_error_is_not_corrected_when_transcription_matches():
    """原图数学错误但候选忠实转录：一致通过，不产生修正。"""

    request = _request(stem_text="已知 $1+1=3$，求 $x$。", answer_text="3")
    payload = _v4(
        request,
        source_content={"answer": "present", "solution": "absent", "notes": "absent"},
        field_checks={
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "ok",
            "solution_text": "not_applicable",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "not_applicable",
        },
    )
    decision = _evaluate(payload, request)

    assert decision.status == "passed"
    assert decision.corrections == {}
    assert decision.result["applied_corrections"] == []


# --------------------------------------------------- 不确定/伪造/非法类型失败


def test_uncertain_correction_is_not_applied_and_stays_needs_review():
    """certainty=uncertain 的修正只保留建议，结论 needs_review，内容不变。"""

    request = _request()
    decision = _evaluate(_missing_answer_payload(request, certainty="uncertain"), request)

    assert decision.status == "needs_review"
    assert decision.corrections == {}
    assert decision.result["applied_corrections"] == []
    assert {issue["code"] for issue in decision.issues} >= {"ai_review_correction_pending"}


def test_uncertain_issue_on_same_field_blocks_confirmed_application():
    """同字段存在 uncertain issue 时，即使 correction 标为 confirmed 也不应用。"""

    request = _request()
    payload = _missing_answer_payload(request)
    payload["issues"] = [{
        "code": "answer_illegible",
        "field": "answer_text",
        "certainty": "uncertain",
        "message": "答案位置有涂改，无法确认",
        "evidence": _evidence(),
    }]
    decision = _evaluate(payload, request)

    assert decision.status == "needs_review"
    assert decision.corrections == {}
    assert decision.result["applied_corrections"] == []
    assert any(issue["code"] == "answer_illegible" for issue in decision.issues)


def test_model_supplied_applied_corrections_is_rejected():
    """模型响应带 applied_corrections（服务端字段）必须整份拒绝。"""

    request = _request()
    payload = _v4(request, applied_corrections=[{
        "field": "answer_text", "before": None, "after": "C", "source": "original",
        "reason": "伪造", "evidence": _evidence(), "model": MODEL,
    }])
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_invalid_response"


@pytest.mark.parametrize("value", [["C"], {"answer": "C"}, 7, True])
def test_illegal_text_correction_value_type_is_rejected(value):
    """文本字段只接受原文串（或删除时的空值），结构/数字等非法类型整份拒绝。"""

    request = _request()
    payload = _missing_answer_payload(request)
    payload["corrections"][0]["value"] = value
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_invalid_response"


def test_correction_cannot_invent_answer_absent_in_source():
    """原图 absent 时不得用 correction 生成答案解析。"""

    request = _request()
    payload = _v4(
        request,
        source_content={"answer": "absent", "solution": "absent", "notes": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
            "solution_text": "not_applicable", "figures": "not_applicable",
            "notes_text": "not_applicable", "formulas": "not_applicable",
        },
        corrections=[{
            "field": "answer_text", "value": "C", "source": "original",
            "certainty": "confirmed", "reason": "补一个答案", "evidence": _evidence(),
        }],
    )
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_invalid_response"


def test_noop_correction_is_rejected():
    """修正后与候选相同的 no-op 不得伪装成已应用修正。"""

    request = _request(answer_text="C")
    payload = _missing_answer_payload(request)
    payload["corrections"][0]["value"] = "C"
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_invalid_response"


# --------------------------------------------------------- 证据/身份/图片围栏


def test_evidence_from_another_question_image_is_rejected():
    """跨题素材（非本次送审图片）作为证据必须拒绝。"""

    request = _request()
    payload = _missing_answer_payload(request)
    payload["corrections"][0]["evidence"] = _evidence("part:p999")
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_image_coverage"


def test_incomplete_image_coverage_is_rejected():
    """未核对全部来源图片不得得出任何结论。"""

    request = _request()
    request["images"] = [dict(IMAGE), {"image_id": "part:p2", "role": "solution", "mime_type": "image/png"}]
    payload = _v4(request, inspected_image_ids=["part:p1"])
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_image_coverage"


# ------------------------------------------------- 不自动应用/不消解未知门禁


def test_figures_correction_stays_pending_and_requires_human():
    """figures 永不自动应用，保留修正建议与人工结论。"""

    request = _request(
        question_type="choice",
        options_json={"options": [{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}]},
        figures=[{"figure_id": "f1", "role": "stem"}],
    )
    payload = _v4(
        request,
        content_checks={"source_completeness": "complete", "transcription": "consistent",
                        "figure_correspondence": "matched"},
        field_checks={
            "stem_text": "ok", "options_json": "ok", "answer_text": "not_applicable",
            "solution_text": "not_applicable", "figures": "misplaced",
            "notes_text": "not_applicable", "formulas": "not_applicable",
        },
        corrections=[{
            "field": "figures", "value": [{"figure_id": "f1", "role": "solution"}],
            "source": "original", "certainty": "confirmed", "reason": "配图应属于解析",
            "evidence": _evidence(),
        }],
    )
    decision = _evaluate(payload, request)

    assert decision.status == "needs_review"
    assert decision.corrections == {}
    assert decision.result["applied_corrections"] == []
    assert {issue["code"] for issue in decision.issues} >= {"ai_review_correction_pending"}


def test_unknown_hard_gate_is_not_resolved_by_confirmed_correction():
    """确定修正只消解对应门禁，未知结构门禁仍拦人工。"""

    request = _request()
    decision = _evaluate(_missing_answer_payload(request), request, blockers=["unknown_structural_gate"])

    assert decision.status == "needs_review"
    assert decision.corrections == {"answer_text": "C"}
    assert decision.result["applied_corrections"][0]["field"] == "answer_text"
    assert any(issue["code"] == "ai_review_structural_gate" for issue in decision.issues)


def test_confirmed_correction_with_uncertain_issue_saves_but_needs_review():
    """同响应内确定修正与不确定问题并存：修正可应用，结论仍 needs_review。"""

    request = _request()
    payload = _missing_answer_payload(request)
    payload["issues"] = [{
        "code": "figure_blurry",
        "field": "figures",
        "certainty": "uncertain",
        "message": "配图模糊，无法确认是否对应",
        "evidence": _evidence(),
    }]
    decision = _evaluate(payload, request)

    assert decision.status == "needs_review"
    assert decision.corrections == {"answer_text": "C"}
    assert decision.result["applied_corrections"][0]["after"] == "C"
    assert any(issue["code"] == "figure_blurry" for issue in decision.issues)


# ------------------------------------------------------------- 历史 wire 兼容


def test_v3_wire_payload_is_never_auto_applied():
    """旧 v3 响应仍按 v3 合同评估：修正只是建议，不进入内容。"""

    request = _request()
    request["response_schema"] = "question-ai-review-transcription-v3"
    payload = {
        "schema_version": "question-ai-review-transcription-v3",
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": ["part:p1"],
        "content_checks": {"source_completeness": "complete", "transcription": "consistent",
                           "figure_correspondence": "not_applicable"},
        "source_content": {"answer": "present", "solution": "absent"},
        "field_checks": {"stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
                         "solution_text": "not_applicable", "figures": "not_applicable"},
        "corrections": [{
            "field": "answer_text", "value": "C", "source": "original",
            "reason": "原图有答案", "evidence": _evidence(),
        }],
        "source_conflicts": [],
        "issues": [],
    }
    decision = _evaluate(payload, request)

    assert decision.corrections == {}
    assert decision.result.get("applied_corrections") is None
    assert decision.status == "needs_review"


def test_v3_shape_under_v4_marker_is_rejected():
    """新 prepare 固定 v4 时，旧 v3 形状响应不能降级通过。"""

    request = _request()
    payload = _v4(request)
    payload["schema_version"] = "question-ai-review-transcription-v3"
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_invalid_response"


def test_confirmed_options_correction_normalizes_key_to_label_for_binding():
    """v4 修正里的兼容 key 必须按 label 保存，配图发布门禁可直接通过。"""

    from app.services.questions.option_figures import require_option_figure_binding

    request = _request(
        question_type="choice",
        options_json={"options": [{"label": "A", "text": "甲"}, {"label": "B", "text": "乙"}]},
    )
    payload = _v4(
        request,
        field_checks={
            "stem_text": "ok", "options_json": "incorrect", "answer_text": "not_applicable",
            "solution_text": "not_applicable", "figures": "not_applicable",
            "notes_text": "not_applicable", "formulas": "not_applicable",
        },
        corrections=[{
            "field": "options_json",
            "value": {"options": [{"key": "A", "text": "甲原"}, {"key": "B", "text": "乙原"}]},
            "source": "original", "certainty": "confirmed",
            "reason": "原图选项文字为甲原/乙原", "evidence": _evidence(),
        }],
    )
    decision = _evaluate(payload, request)

    assert decision.status == "passed", decision.issues
    corrected = decision.corrections["options_json"]
    assert corrected == {"options": [{"label": "A", "text": "甲原"}, {"label": "B", "text": "乙原"}]}
    assert "key" not in json.dumps(corrected)
    # 审计里的 after 与真正保存值一致，不是临时规范化的另一份结构。
    assert decision.result["applied_corrections"][0]["after"] == corrected
    require_option_figure_binding(corrected, [{"role": "stem", "option_label": "A"}])


def test_missing_pure_field_heading_is_not_a_substantive_difference():
    """原图缺【解析】标题但正文一致：按正常枚举通过，不因标题缺失告警。"""

    request = _request(
        stem_text="求 $x$ 的值。",
        solution_text="因为 $x=1$，所以成立。",
    )
    payload = _v4(
        request,
        source_content={"answer": "absent", "solution": "present", "notes": "absent"},
        field_checks={
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "not_applicable",
            "solution_text": "ok", "figures": "not_applicable",
            "notes_text": "not_applicable", "formulas": "not_applicable",
        },
    )
    decision = _evaluate(payload, request)

    assert decision.status == "passed"
    assert decision.issues == []
    assert decision.corrections == {}


def test_identity_mismatch_is_rejected():
    """候选/材料身份或输入摘要不一致时，服务端拒绝应用任何修正。"""

    request = _request()
    payload = _missing_answer_payload(request)
    payload["input_content_hash"] = "c" * 64
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_identity_mismatch"

    payload = _missing_answer_payload(request)
    payload["candidate_id"] = "0f0f0f0f-0000-0000-0000-0000000000ff"
    with pytest.raises(ReviewFailure) as error:
        _evaluate(payload, request)
    assert error.value.code == "ai_review_identity_mismatch"


# ------------------------------------------------------- 图文 v3 纯值契约重放


def _v3_request(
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
    return {
        "schema": "question-ai-review-v1",
        "response_schema": TRANSCRIPTION_SCHEMA,
        "job_id": "job-1",
        "candidate_id": "cand-1",
        "question_key": "q0001",
        "bundle_hash": "b" * 64,
        "input_content_hash": "a" * 64,
        "candidate": {
            "question_type": question_type,
            "stem_text": "题干",
            "options_json": options_json,
            "answer_text": answer_text,
            "solution_text": solution_text,
            "formulas": None,
            "figures": None,
        },
        "source_context": {"pipeline_version": "mineru-region-v1", "source_edition": None},
        "content_provenance": {},
        "bundle": {
            "question_key": "q0001", "question_no": "1", "bundle_hash": "b" * 64,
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
        "model": dict(MODEL),
    }


def _v3_response(request: dict) -> dict:
    return {
        "schema_version": TRANSCRIPTION_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "content_checks": {"source_completeness": "complete", "transcription": "consistent",
                           "figure_correspondence": "not_applicable"},
        "source_content": {"answer": "absent", "solution": "absent"},
        "field_checks": {"stem_text": "ok", "options_json": "not_applicable",
                         "answer_text": "not_applicable", "solution_text": "not_applicable",
                         "figures": "not_applicable"},
        "corrections": [], "source_conflicts": [], "issues": [],
    }


def _v3_evidence(request: dict) -> dict:
    return {"image_ids": [request["images"][0]["image_id"]], "observation": "送审图片中的原文"}


def _v3_issue(request: dict, field: str, certainty: str = "confirmed") -> dict:
    return {"code": "transcription_difference", "field": field, "certainty": certainty,
            "message": "图文需要核对", "evidence": _v3_evidence(request)}


def test_source_without_answers_and_solutions_passes_without_additions():
    request = _v3_request()
    decision = evaluate_response(_v3_response(request), request, blockers=[])
    assert decision.status == "passed"
    assert decision.additions == {}
    assert set(decision.checks) == {
        "source_completeness", "question_completeness", "figure_correspondence", "transcription",
        "options_and_formulas", "answer_presence", "solution_presence",
    }
    assert "answer_correctness" not in decision.checks
    assert decision.result["schema_version"] == TRANSCRIPTION_SCHEMA


def test_original_math_errors_do_not_add_math_gate():
    request = _v3_request(answer_text="原图答案 A", solution_text="原图的错误推导",
                          answer_state="selected", solution_state="selected")
    response = _v3_response(request)
    response["source_content"] = {"answer": "present", "solution": "present"}
    response["field_checks"].update(answer_text="ok", solution_text="ok")
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "passed"
    assert decision.additions == {}
    assert "禁止解题、验算" in TRANSCRIPTION_V3_SYSTEM_PROMPT
    assert "不得纠正来源的数学错误" in TRANSCRIPTION_V3_SYSTEM_PROMPT


def test_source_role_metadata_conflict_alone_does_not_block():
    request = _v3_request(answer_text="C")
    response = _v3_response(request)
    response["source_content"]["answer"] = "present"
    response["field_checks"]["answer_text"] = "ok"
    response["source_conflicts"] = [{"field": "bundle.answer_state", "declared": "source_absent",
                                     "observed": "present", "evidence": _v3_evidence(request)}]
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "passed"
    assert decision.result["source_conflicts"]


def test_source_present_candidate_empty_requires_review_not_generation():
    request = _v3_request()
    response = _v3_response(request)
    response["source_content"]["answer"] = "present"
    response["field_checks"]["answer_text"] = "missing"
    response["corrections"] = [{"field": "answer_text", "value": "C", "source": "original",
                                "reason": "图片有答案但字段为空", "evidence": _v3_evidence(request)}]
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "needs_review"
    assert decision.additions == {}
    assert request["candidate"]["answer_text"] is None


@pytest.mark.parametrize("kind", ["unsupported_text", "uncertain", "incomplete", "wrong_figure"])
def test_actual_transcription_uncertainty_and_bad_materials_require_review(kind):
    request = _v3_request(answer_text="多出的答案" if kind == "unsupported_text" else None)
    response = _v3_response(request)
    if kind == "unsupported_text":
        response["field_checks"]["answer_text"] = "incorrect"
        response["issues"] = [_v3_issue(request, "answer_text")]
    elif kind == "uncertain":
        response["source_content"]["answer"] = "uncertain"
        response["field_checks"]["answer_text"] = "uncertain"
        response["issues"] = [_v3_issue(request, "answer_text", "uncertain")]
    elif kind == "incomplete":
        response["content_checks"]["source_completeness"] = "incomplete"
        response["issues"] = [_v3_issue(request, "source_completeness")]
    else:
        response["content_checks"]["figure_correspondence"] = "mismatched"
        response["field_checks"]["figures"] = "incorrect"
        response["issues"] = [_v3_issue(request, "figures")]
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "needs_review"
    assert decision.additions == {}


@pytest.mark.parametrize("mutation", [
    "generation", "mathematics", "v2", "identity", "fake_image", "missing_image", "duplicate_json",
    "empty_answer_ok", "stem_not_applicable", "choice_not_applicable", "figure_not_applicable",
])
def test_v3_rejects_invalid_wire_and_inapplicable_bypasses(mutation):
    request = _v3_request()
    response = _v3_response(request)
    if mutation == "generation":
        response["generated_content"] = {"answer_text": None, "solution_text": None}
    elif mutation == "mathematics":
        response["content_checks"]["answer_correctness"] = "correct"
    elif mutation == "v2":
        response["schema_version"] = "question-ai-review-compact-v2"
    elif mutation == "identity":
        response["candidate_id"] = "some-other-candidate"
    elif mutation == "fake_image":
        response["inspected_image_ids"] = ["part:other"]
    elif mutation == "missing_image":
        response["inspected_image_ids"] = []
    elif mutation == "duplicate_json":
        raw = json.dumps(response)
        response = '{"candidate_id":"fake",' + raw[1:]
    elif mutation == "empty_answer_ok":
        response["source_content"]["answer"] = "present"
        response["field_checks"]["answer_text"] = "ok"
    elif mutation == "stem_not_applicable":
        response["field_checks"]["stem_text"] = "not_applicable"
    elif mutation == "choice_not_applicable":
        request["candidate"]["question_type"] = "choice"
    else:
        request["bundle"]["figure_assets"] = [{"figure_id": "f-real"}]
    with pytest.raises(ReviewFailure):
        evaluate_response(response, request, blockers=[])


def test_real_structural_blocker_cannot_be_projected_away():
    request = _v3_request()
    decision = evaluate_response(_v3_response(request), request, blockers=["missing_figure"])
    assert decision.status == "needs_review"
    assert any(item["code"] == "ai_review_structural_gate" for item in decision.issues)


def test_public_result_is_strict_and_does_not_leak_private_response():
    request = _v3_request()
    result = evaluate_response(_v3_response(request), request, blockers=[]).result
    record = {"schema": "question-ai-review-v1", "status": "passed", "result": result,
              "_validated_response": {"private": "secret"}, "_input_snapshot": {"token": "secret"}}
    public = serialize_ai_review(record)
    assert public["result"] == result
    assert "secret" not in json.dumps(public)
    assert serialize_transcription_result({**result, "private": "secret"}) is None
