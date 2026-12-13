"""图文 v3 的纯值合同：缺原文可空、拒生成/验算、规则快照不回退。"""
from copy import deepcopy
import json

import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_transcription import (
    SYSTEM_PROMPT, TRANSCRIPTION_SCHEMA, serialize_transcription_result,
)
from app.services.imports.ai_review_config import (
    RULE_ASSEMBLY_STRATEGY, ai_review_enabled, rule_assembly_enabled,
)
from app.services.imports.recognition import LAYOUT_PURPOSE, VISION_PURPOSE, recognition_fields
from app.services.imports.review_mode import automatic_review_enabled, recognition_requires_human
from app.services.questions.content_provenance import serialize_ai_review
from app.utils.errors import BusinessError
from tests.test_ai_review_compact_contract import _request
from tests.test_ai_review_config import _binding, _inputs


def transcription_response(request):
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


def transcription_request(**kwargs):
    request = _request(**kwargs)
    request["response_schema"] = TRANSCRIPTION_SCHEMA
    return request


def evidence(request):
    return {"image_ids": [request["images"][0]["image_id"]], "observation": "送审图片中的原文"}


def issue(request, field, certainty="confirmed"):
    return {"code": "transcription_difference", "field": field, "certainty": certainty,
            "message": "图文需要核对", "evidence": evidence(request)}


def rule_inputs():
    return _inputs(
        recognition_strategy=RULE_ASSEMBLY_STRATEGY, recognition_mode="mineru",
        reuse_policy="whole-mineru-reuse-v1", reuse_extraction_version="confirmed-block-fields-v2",
        layout_binding=_binding(purpose=VISION_PURPOSE, requested_purpose=LAYOUT_PURPOSE),
        mineru_config={}, layout_config={},
    )


def test_source_without_answers_and_solutions_passes_without_additions():
    request = transcription_request()
    decision = evaluate_response(transcription_response(request), request, blockers=[])
    assert decision.status == "passed"
    assert decision.additions == {}
    assert set(decision.checks) == {
        "source_completeness", "question_completeness", "figure_correspondence", "transcription",
        "options_and_formulas", "answer_presence", "solution_presence",
    }
    assert "answer_correctness" not in decision.checks
    assert decision.result["schema_version"] == TRANSCRIPTION_SCHEMA


def test_original_math_errors_do_not_add_math_gate():
    request = transcription_request(answer_text="原图答案 A", solution_text="原图的错误推导",
                                    answer_state="selected", solution_state="selected")
    response = transcription_response(request)
    response["source_content"] = {"answer": "present", "solution": "present"}
    response["field_checks"].update(answer_text="ok", solution_text="ok")
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "passed"
    assert decision.additions == {}
    assert "禁止解题、验算" in SYSTEM_PROMPT
    assert "不得纠正来源的数学错误" in SYSTEM_PROMPT


def test_source_role_metadata_conflict_alone_does_not_block():
    request = transcription_request(answer_text="C")
    response = transcription_response(request)
    response["source_content"]["answer"] = "present"
    response["field_checks"]["answer_text"] = "ok"
    response["source_conflicts"] = [{"field": "bundle.answer_state", "declared": "source_absent",
                                     "observed": "present", "evidence": evidence(request)}]
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "passed"
    assert decision.result["source_conflicts"]


def test_source_present_candidate_empty_requires_review_not_generation():
    request = transcription_request()
    response = transcription_response(request)
    response["source_content"]["answer"] = "present"
    response["field_checks"]["answer_text"] = "missing"
    response["corrections"] = [{"field": "answer_text", "value": "C", "source": "original",
                                "reason": "图片有答案但字段为空", "evidence": evidence(request)}]
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "needs_review"
    assert decision.additions == {}
    assert request["candidate"]["answer_text"] is None


@pytest.mark.parametrize("kind", ["unsupported_text", "uncertain", "incomplete", "wrong_figure"])
def test_actual_transcription_uncertainty_and_bad_materials_require_review(kind):
    request = transcription_request(answer_text="多出的答案" if kind == "unsupported_text" else None)
    response = transcription_response(request)
    if kind == "unsupported_text":
        response["field_checks"]["answer_text"] = "incorrect"
        response["issues"] = [issue(request, "answer_text")]
    elif kind == "uncertain":
        response["source_content"]["answer"] = "uncertain"
        response["field_checks"]["answer_text"] = "uncertain"
        response["issues"] = [issue(request, "answer_text", "uncertain")]
    elif kind == "incomplete":
        response["content_checks"]["source_completeness"] = "incomplete"
        response["issues"] = [issue(request, "source_completeness")]
    else:
        response["content_checks"]["figure_correspondence"] = "mismatched"
        response["field_checks"]["figures"] = "incorrect"
        response["issues"] = [issue(request, "figures")]
    decision = evaluate_response(response, request, blockers=[])
    assert decision.status == "needs_review"
    assert decision.additions == {}


@pytest.mark.parametrize("mutation", [
    "generation", "mathematics", "v2", "identity", "fake_image", "missing_image", "duplicate_json",
    "empty_answer_ok", "stem_not_applicable", "choice_not_applicable", "figure_not_applicable",
])
def test_v3_rejects_invalid_wire_and_inapplicable_bypasses(mutation):
    request = transcription_request()
    response = transcription_response(request)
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
    request = transcription_request()
    decision = evaluate_response(transcription_response(request), request, blockers=["missing_figure"])
    assert decision.status == "needs_review"
    assert any(item["code"] == "ai_review_structural_gate" for item in decision.issues)


def test_public_result_is_strict_and_does_not_leak_private_response():
    request = transcription_request()
    result = evaluate_response(transcription_response(request), request, blockers=[]).result
    record = {"schema": "question-ai-review-v1", "status": "passed", "result": result,
              "_validated_response": {"private": "secret"}, "_input_snapshot": {"token": "secret"}}
    public = serialize_ai_review(record)
    assert public["result"] == result
    assert "secret" not in json.dumps(public)
    assert serialize_transcription_result({**result, "private": "secret"}) is None


def test_rule_snapshot_is_strict_copyable_and_not_forced_to_manual_review():
    inputs = rule_inputs()
    before = deepcopy(inputs)
    assert ai_review_enabled(inputs)
    assert rule_assembly_enabled(inputs)
    assert automatic_review_enabled(type("Job", (), {"stage_inputs": inputs})())
    assert not recognition_requires_human(inputs)
    copied = recognition_fields(inputs)
    assert copied["recognition_mode"] == "mineru"
    assert copied["reuse_extraction_version"] == "confirmed-block-fields-v2"
    assert "extract_binding" not in copied
    copied["layout_config"]["changed"] = True
    assert inputs == before
    with pytest.raises(BusinessError):
        recognition_fields({**inputs, "layout_binding": {}})  # 缺失冻结的角色/用途不能恢复执行。
    assert recognition_requires_human({"reuse_policy": "whole-mineru-reuse-v1"})


@pytest.mark.parametrize("change", [
    {"pipeline_version": "zjw-question-llm-v1"}, {"recognition_mode": "vision_llm"},
    {"reuse_extraction_version": "confirmed-spans-v1"}, {"review_mode": "manual"},
    {"extract_binding": {}}, {"recognition_review": {}}, {"layout_binding": None},
])
def test_rule_strategy_never_silently_falls_back(change):
    with pytest.raises(BusinessError):
        rule_assembly_enabled({**rule_inputs(), **change})
