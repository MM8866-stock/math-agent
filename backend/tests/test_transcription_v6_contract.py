"""v6 只解析延后与当前选项身份确认，不降低其它门禁。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_transcription_v6 import serialize_transcription_v6_result
from app.services.questions.content_provenance import candidate_content_provenance, mark_human_content_provenance
from tests.test_transcription_v5_contract import request as v5_request, response as v5_response, figure_request

SCHEMA = "question-ai-review-transcription-v6"


def request(**values):
    req = v5_request(**values)
    req["response_schema"] = SCHEMA
    for image in req["images"]:
        image.setdefault("sha256", "d" * 64)
    return req


def response(req):
    data = v5_response(req)
    data.update(schema_version=SCHEMA, solution_regeneration=None)
    return data


def deferred(req):
    data = response(req)
    evidence = {"image_ids": [req["images"][0]["image_id"]], "observation": "原图解析文字污损，无法精确转录"}
    data["field_checks"]["solution_text"] = "uncertain"
    data["source_content"]["solution"] = "uncertain"
    data["content_checks"]["transcription"] = "uncertain"
    data["solution_regeneration"] = {"field": "solution_text", "reason": "解析文字无法辨清，需后续重新生成", "evidence": evidence}
    data["issues"] = [{"code": "solution_unreadable", "field": "transcription", "certainty": "uncertain", "message": "仅解析正文不清楚", "evidence": evidence, "affected_fields": ["solution_text"]}]
    data["issues"].append({**data["issues"][0], "field": "solution_text"})
    data["unresolved"] = [{"field": field, "code": "source_unreadable", "message": "解析原文无法精确辨认", "evidence": evidence, "affected_fields": ["solution_text"]} for field in ["solution_text", "transcription"]]
    return data


def evaluate(data, req, blockers=()):
    return evaluate_response(data, req, blockers=list(blockers))


def test_only_solution_is_deferred_not_generated_or_claimed_correct():
    req = request(solution_text="原有解析")
    result = evaluate(deferred(req), req)
    assert result.status == "passed", result.issues
    assert result.additions == result.corrections == {}
    assert result.checks["transcription"]["status"] == "deferred"
    marker = result.result["solution_regeneration_required"]
    assert marker["required"] is True and marker["images"][0]["sha256"] == req["images"][0]["sha256"]
    assert serialize_transcription_v6_result(result.result) == result.result
    subject = SimpleNamespace(solution_text="原有解析", split_evidence={"content_provenance": {"solution_regeneration_required": marker}})
    assert candidate_content_provenance(subject)["solution_regeneration_required"] == marker
    subject.solution_text = "人工新解析"
    assert "solution_regeneration_required" not in candidate_content_provenance(subject)
    mark_human_content_provenance(subject, ["solution_text"], candidate=True)
    assert "solution_regeneration_required" not in subject.split_evidence["content_provenance"]


@pytest.mark.parametrize("scope", [[], ["solution_text", "stem_text"], ["stem_text"]])
def test_unassigned_or_mixed_content_issue_is_not_deferred(scope):
    req = request(solution_text="原有解析")
    data = deferred(req)
    data["issues"][0]["affected_fields"] = scope
    data["unresolved"][1]["affected_fields"] = scope
    assert evaluate(data, req).status == "needs_review"


@pytest.mark.parametrize("blocker", ["unknown_gate", "figure_asset_missing", "option_figure_missing", "source_crop_incomplete"])
def test_solution_marker_cannot_clear_other_hard_gates(blocker):
    req = request()
    result = evaluate(deferred(req), req, [blocker])
    assert result.status == "needs_review"
    assert any(blocker in issue["message"] for issue in result.issues)


@pytest.mark.parametrize("field", ["stem_text", "answer_text", "options_json", "figures", "formulas", "notes_text"])
def test_other_uncertain_fields_still_need_review(field):
    req = request()
    data = deferred(req)
    data["field_checks"][field] = "uncertain"
    evidence = data["solution_regeneration"]["evidence"]
    data["unresolved"].append({"field": field, "code": "ambiguous", "message": "该字段仍有疑问", "evidence": evidence, "affected_fields": [field]})
    data["issues"].append({"field": field, "code": "other_uncertain", "message": "该字段仍有疑问", "certainty": "uncertain", "evidence": evidence, "affected_fields": [field]})
    assert evaluate(data, req).status == "needs_review"


def test_marker_requires_real_source_images_and_field_specific_obstacle():
    req = request()
    data = deferred(req)
    data["solution_regeneration"]["evidence"]["image_ids"] = ["part:other"]
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_current_explicit_options_clear_old_diagnostics_without_noop():
    req = request(question_type="choice", options_json={"options": [{"label": label, "text": str(i)} for i, label in enumerate("ABCD")]})
    data = response(req)
    data["field_checks"]["options_json"] = "ok"
    result = evaluate(data, req, ["option_labels_incomplete", "option_prefix_unresolved"])
    assert result.status == "passed" and result.corrections == {}
    req["response_schema"] = "question-ai-review-transcription-v5"
    old = deepcopy(data)
    old.pop("solution_regeneration")
    old["schema_version"] = req["response_schema"]
    assert evaluate(old, req, ["option_labels_incomplete"]).status == "needs_review"


def test_missing_figure_cannot_clear_old_option_diagnostic():
    req = figure_request(options={"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]})
    req["response_schema"] = SCHEMA
    req["candidate"]["figures"] = None
    data = response(req)
    data["field_checks"]["options_json"] = "ok"
    with pytest.raises(ReviewFailure):
        evaluate(data, req, ["option_labels_incomplete"])


@pytest.mark.parametrize("key", ["solution_regeneration_required", "deferred_issues", "repair_outcomes"])
def test_model_cannot_forge_server_deferred_markers(key):
    req = request()
    data = response(req)
    data[key] = []
    with pytest.raises(ReviewFailure):
        evaluate(data, req)
