"""v6 只解析延后与当前选项身份确认，不降低其它门禁。"""
from copy import deepcopy
from dataclasses import replace
import json
import re
from types import SimpleNamespace

import pytest

from app.services.imports.ai_review_compact import Evidence
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, review_echo_token
from app.services.imports.ai_review_transcription_v4 import FieldChecks, SourceContent
from app.services.imports.ai_review_transcription_v6 import (
    SYSTEM_PROMPT, TranscriptionV6Response, V6Issue, V6Unresolved, serialize_transcription_v6_result,
)
from app.services.questions.content_provenance import candidate_content_provenance, mark_human_content_provenance
from tests.test_transcription_v5_contract import (
    correction, figure_request, issue, request as v5_request, response as v5_response, unresolved,
)

SCHEMA = "question-ai-review-transcription-v6"
IDENTITY_FIELDS = ("candidate_id", "bundle_hash", "input_content_hash")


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


def token_response(data, req):
    return {"echo_token": req["echo_token"], **{key: value for key, value in data.items() if key not in IDENTITY_FIELDS}}


def test_prompt_has_one_compact_complete_live_v6_template():
    assert len(SYSTEM_PROMPT) <= 5500  # 比旧版 7146 字符至少短 23%。
    template, _ = json.JSONDecoder().raw_decode(SYSTEM_PROMPT[SYSTEM_PROMPT.index('{"schema_version"'):])
    assert SYSTEM_PROMPT.count('"schema_version"') == 1
    assert template["schema_version"] == SCHEMA
    assert set(template) == (set(TranscriptionV6Response.model_fields) - set(IDENTITY_FIELDS)) | {"echo_token"}
    assert template["solution_regeneration"] is None and template["confirmed_formula_figure_ids"] == []
    assert template["source_content"] == dict.fromkeys(SourceContent.model_fields, "present/absent/uncertain")
    required_field_checks = [
        name for name, field in FieldChecks.model_fields.items() if field.is_required()
    ]
    assert template["field_checks"] == dict.fromkeys(
        required_field_checks, "ok/missing/misplaced/incorrect/uncertain/not_applicable",
    )
    assert set(FieldChecks.model_fields) - set(required_field_checks) == {"analysis_text", "key_point_text"}
    assert '"S"' not in SYSTEM_PROMPT and '"F"' not in SYSTEM_PROMPT
    for name, schema in (("issues", V6Issue), ("unresolved", V6Unresolved)):
        line = next(line for line in SYSTEM_PROMPT.splitlines() if line.startswith(f"{name} 元素 "))
        item = schema.model_validate_json(line[line.index("{"):])
        assert set(item.evidence.model_fields_set) == set(Evidence.model_fields)
        assert set(item.model_fields_set) == set(schema.model_fields)
        assert item.affected_fields == [item.field]
        if isinstance(item, V6Issue):
            assert item.resolved_by == [item.field]


def test_short_echo_restores_canonical_identity_for_replay():
    req = request(solution_text="原有解析")
    req["echo_token"] = review_echo_token(req)
    assert re.fullmatch(r"[a-f0-9]{12}", req["echo_token"])
    legacy = deferred(req)
    compact = token_response(legacy, req)
    decision = evaluate(json.dumps(compact), req)
    replay_request = {key: value for key, value in req.items() if key != "echo_token"}
    assert decision.status == "passed"
    assert {field: decision.response[field] for field in IDENTITY_FIELDS} == {field: req[field] for field in IDENTITY_FIELDS}
    assert "echo_token" not in decision.response
    assert evaluate(decision.response, replay_request) == evaluate(legacy, req) == decision


@pytest.mark.parametrize("field", [*IDENTITY_FIELDS, "echo_token"])
@pytest.mark.parametrize("value", ["f" * 64, None])
def test_echo_does_not_override_explicit_mismatched_identity(field, value):
    req = request()
    req["echo_token"] = review_echo_token(req)
    data = token_response(response(req), req)
    data[field] = value
    with pytest.raises(ReviewFailure) as exc:
        evaluate(data, req)
    assert exc.value.code == "ai_review_identity_mismatch"


def test_short_echo_is_tied_to_all_three_identity_fields_and_required_without_full_identity():
    req = request()
    req["echo_token"] = review_echo_token(req)
    data = token_response(response(req), req)
    for field in IDENTITY_FIELDS:
        unrelated = {**req, field: "f" * 64}
        unrelated["echo_token"] = review_echo_token(unrelated)
        assert unrelated["echo_token"] != req["echo_token"]
        with pytest.raises(ReviewFailure) as exc:
            evaluate(data, unrelated)
        assert exc.value.code == "ai_review_identity_mismatch"
    data.pop("echo_token")
    data["candidate_id"] = req["candidate_id"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate(data, req)
    assert exc.value.code == "ai_review_invalid_response"
    assert "echo_token" in exc.value.diagnostic
    assert req["bundle_hash"] not in exc.value.diagnostic


def test_only_solution_is_deferred_not_generated_or_claimed_correct():
    req = request(solution_text="原有解析")
    result = evaluate(deferred(req), req)
    assert result.status == "passed", result.issues
    assert result.additions == result.corrections == {}
    assert result.checks["transcription"]["status"] == "deferred"
    marker = result.result["solution_regeneration_required"]
    assert marker["required"] is True and marker["images"][0]["sha256"] == req["images"][0]["sha256"]
    # 历史结果可省略纯公式确认，公开回复显式给空数组，不能凭空获得公式豁免。
    assert serialize_transcription_v6_result(result.result) == {**result.result, "confirmed_formula_figure_ids": []}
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
    from app.services.imports.ai_review_text import structural_problem

    assert result.status == "needs_review"
    assert any(issue["code"] == "ai_review_structural_gate" and issue["message"] == structural_problem(blocker) for issue in result.issues)


@pytest.mark.parametrize("material_blocker", [None, "source_crop_incomplete", "source_content_unavailable", "figure_asset_missing"])
def test_structure_conflict_allows_confirmed_typo_repair_but_never_overrides_material_gates(material_blocker):
    req = request(stem_text="已知乙产的产量，求概率。")
    data = response(req)
    data["content_checks"]["transcription"] = "needs_correction"
    data["field_checks"]["stem_text"] = "incorrect"
    fixed = "已知乙厂的产量，求概率。"
    data["corrections"] = [correction("stem_text", fixed)]
    blockers = ["source_structure_conflict"]
    if material_blocker:
        blockers.append(material_blocker)

    result = evaluate(data, req, blockers)

    if material_blocker:
        from app.services.imports.ai_review_text import structural_problem

        assert result.status == "needs_review" and result.corrections == {}
        assert result.result["repair_outcomes"][0]["code"] == "asset_unavailable"
        assert any(item["message"] == structural_problem(material_blocker) for item in result.issues)
    else:
        assert result.status == "passed", result.issues
        assert result.corrections == {"stem_text": fixed}


@pytest.mark.parametrize("completeness", ["complete", "incomplete", "uncertain"])
def test_structure_conflict_requires_explicit_source_completeness_to_pass(completeness):
    req = request()
    data = response(req)
    data["content_checks"]["source_completeness"] = completeness
    if completeness != "complete":
        data["unresolved"] = [dict(unresolved("source_completeness", "source_incomplete"), affected_fields=["stem_text"])]
        data["issues"] = [issue("source_completeness", certainty="uncertain" if completeness == "uncertain" else "confirmed",
                                affected_fields=["stem_text"])]

    result = evaluate(data, req, ["source_structure_conflict"])

    assert result.corrections == {}
    if completeness == "complete":
        assert result.status == "passed", result.issues
    else:
        from app.services.imports.ai_review_text import structural_problem

        assert result.status == "needs_review"
        assert any(item["message"] == structural_problem("source_structure_conflict") for item in result.issues)


@pytest.mark.parametrize("diagnostic", ["unresolved", "linked_issue"])
def test_structure_conflict_cannot_enable_repair_when_the_same_review_reports_missing_source(diagnostic):
    req = request(stem_text="已知乙产的产量，求概率。")
    data = response(req)
    data["content_checks"]["transcription"] = "needs_correction"
    data["field_checks"]["stem_text"] = "incorrect"
    data["corrections"] = [correction("stem_text", "已知乙厂的产量，求概率。")]
    if diagnostic == "unresolved":
        data["unresolved"] = [dict(unresolved("source_completeness", "source_incomplete"), affected_fields=["stem_text"])]
    else:
        data["issues"] = [issue("source_completeness", code="source_incomplete",
                                affected_fields=["stem_text"], resolved_by=["stem_text"])]

    result = evaluate(data, req, ["source_structure_conflict"])

    assert result.status == "needs_review" and result.corrections == {}
    assert any(row["code"] == "source_incomplete" and row["status"] == "blocked"
               for row in result.result["repair_outcomes"])


def test_only_passed_review_clears_the_structure_source_approval_gate():
    from app.services.imports.ai_review import _apply_transcription_corrections
    from app.services.questions.source_review import approval_blockers

    req = request()
    evidence = {"problems": ["source_structure_conflict"]}
    candidate = SimpleNamespace(**req["candidate"], split_evidence=evidence, hard_gate_failed=True)
    decision = evaluate(response(req), req, evidence["problems"])

    _apply_transcription_corrections(None, candidate, evidence, {}, replace(decision, status="needs_review"), request=req)
    assert approval_blockers(candidate) == ["source_structure_conflict"] and candidate.hard_gate_failed

    _apply_transcription_corrections(None, candidate, evidence, {}, decision, request=req)
    assert approval_blockers(candidate) == [] and not candidate.hard_gate_failed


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
    # V5 也允许逐项核实过的显式连续标签消解旧诊断，不要求写入无变化的替换。
    confirmed = evaluate(old, req, ["option_labels_incomplete"])
    assert confirmed.status == "passed" and confirmed.corrections == {}


@pytest.mark.parametrize("labels", ["ABCE", "ABCC"])
def test_v5_cannot_clear_missing_or_duplicate_labels_by_saying_ok(labels):
    req = v5_request(question_type="choice", options_json={
        "options": [{"label": label, "text": str(i)} for i, label in enumerate(labels)],
    })
    data = v5_response(req)
    data["field_checks"]["options_json"] = "ok"
    blocked = evaluate(data, req, ["option_labels_incomplete"])
    assert blocked.status == "needs_review" and blocked.corrections == {}
    assert any(row["code"] == "ai_review_structural_gate" for row in blocked.issues)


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
