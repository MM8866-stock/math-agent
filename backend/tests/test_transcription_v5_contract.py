"""审核 v5 闭环合同：确定错误必须修复、配图仅语义变化及修后真实结果。"""
from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_transcription_v5 import resolved_problem_codes
from tests.test_transcription_v4_contract import _evidence, _request as _v4_request, _v4

SCHEMA = "question-ai-review-transcription-v5"
ASSET = "10000000-0000-0000-0000-000000000001"
SHA = "c" * 64


def request(**overrides):
    result = _v4_request(**overrides)
    result["response_schema"] = SCHEMA
    return result


def response(req, **overrides):
    result = _v4(req)
    result.update(schema_version=SCHEMA, unresolved=[])
    result.update(deepcopy(overrides))
    return result


def correction(field, value, **overrides):
    return {"field": field, "value": value, "source": "original", "certainty": "confirmed",
            "reason": "原图明确印有此内容，候选转录有误", "evidence": _evidence(), **overrides}


def issue(field="stem_text", **overrides):
    return {"code": "transcription_error", "field": field, "certainty": "confirmed",
            "message": "候选与原图不一致", "evidence": _evidence(), **overrides}


def unresolved(field="stem_text", code="source_unreadable"):
    return {"field": field, "code": code, "message": "原图该处像素缺损，无法辨认完整文字", "evidence": _evidence()}


def bad_stem(req):
    data = response(req)
    data["field_checks"]["stem_text"] = "incorrect"
    data["content_checks"]["transcription"] = "needs_correction"
    return data


def figure_request(*, options=None):
    req = request(figures=[{"path": "/api/v1/imports/job/question-source-bundles/q0001/figures/f1",
                            "artifact_id": ASSET, "role": "stem"}])
    req["bundle"]["figure_assets"] = [{"figure_id": "f1", "artifact_id": ASSET,
                                      "source_part_id": "p1", "sha256": SHA, "kind": "image"}]
    req["images"].append({"image_id": "figure:f1", "role": "figure:p1", "sha256": SHA, "mime_type": "image/png"})
    if options is not None:
        req["candidate"].update(question_type="choice", options_json=options)
    return req


def figure_response(req, *, role="solution", label=None):
    data = response(req)
    data["field_checks"]["figures"] = "misplaced"
    data["content_checks"]["figure_correspondence"] = "mismatched"
    data["issues"] = [issue("figures")]
    data["corrections"] = [correction("figures", [{"figure_id": "f1", "role": role, "option_label": label}])]
    if req["candidate"]["options_json"] is not None:
        data["field_checks"]["options_json"] = "ok"
    return data


def evaluate(data, req, blockers=()):
    return evaluate_response(data, req, blockers=list(blockers))


def test_normal_absent_content_passes_without_generation():
    req = request()
    decision = evaluate(response(req), req)
    assert decision.status == "passed"
    assert decision.additions == decision.corrections == {}
    assert decision.result["applied_corrections"] == decision.result["repair_outcomes"] == []
    assert not any("correctness" in name for name in decision.checks)


def test_confirmed_issue_alone_is_protocol_failure_not_user_edit_task():
    req = request()
    data = bad_stem(req)
    data["issues"] = [issue()]
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_wrong_field_unresolved_does_not_cover_confirmed_issue():
    req = request()
    data = bad_stem(req)
    data.update(issues=[issue()], unresolved=[unresolved("answer_text")])
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_unrepairable_error_has_specific_reason_and_remains_reviewable():
    req = request()
    data = bad_stem(req)
    data.update(issues=[issue()], unresolved=[unresolved()])
    decision = evaluate(data, req)
    assert decision.status == "needs_review" and decision.corrections == {}
    [outcome] = decision.result["repair_outcomes"]
    assert outcome["field"] == "stem_text" and outcome["status"] == "unresolved"
    assert outcome["code"] == "source_unreadable" and outcome["message"]


def test_real_symbol_correction_has_consistent_checks_result_and_audit():
    req = request(stem_text="：由题意得 x>0。")
    data = bad_stem(req)
    data.update(issues=[issue()], corrections=[correction("stem_text", "∴由题意得 x>0。")])
    decision = evaluate(data, req)
    assert decision.status == "passed", decision.issues
    assert decision.corrections == {"stem_text": "∴由题意得 x>0。"}
    assert decision.result["field_checks"]["stem_text"] == "ok"
    assert decision.result["content_checks"]["transcription"] == "consistent"
    assert decision.checks["transcription"]["status"] == "passed"
    assert decision.result["issues"] == []
    [audit] = decision.result["applied_corrections"]
    assert audit["before"] == "：由题意得 x>0。" and audit["after"] == "∴由题意得 x>0。"
    assert audit["source"] == "original" and audit["model"] == req["model"]
    assert decision.response["field_checks"]["stem_text"] == "incorrect"
    assert decision.result["repair_outcomes"][0]["status"] == "applied"


def test_mixed_safe_fix_and_unreadable_answer_keeps_both_outcomes():
    req = request()
    data = bad_stem(req)
    data["field_checks"]["answer_text"] = "uncertain"
    data["source_content"]["answer"] = "uncertain"
    data.update(corrections=[correction("stem_text", "求 x 的值（x>0）。")],
                issues=[issue(), issue("answer_text", certainty="uncertain")],
                unresolved=[unresolved("answer_text", "ambiguous")])
    decision = evaluate(data, req)
    assert decision.status == "needs_review" and "stem_text" in decision.corrections
    assert "answer_text" not in decision.corrections
    assert {entry["status"] for entry in decision.result["repair_outcomes"]} == {"applied", "unresolved"}
    assert all(entry["field"] != "stem_text" for entry in decision.result["issues"])


@pytest.mark.parametrize("server_key", ["applied_corrections", "repair_outcomes"])
def test_model_cannot_forge_saved_audit_or_server_outcomes(server_key):
    req = request()
    data = response(req)
    data[server_key] = []
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


@pytest.mark.parametrize("code", ["please_edit", "", "math_error"])
def test_unresolved_uses_constrained_real_obstacle_codes(code):
    req = request()
    data = bad_stem(req)
    data.update(issues=[issue()], unresolved=[unresolved(code=code)])
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_asset_role_is_repaired_without_changing_any_identity():
    req = figure_request()
    original = deepcopy(req["candidate"]["figures"])
    decision = evaluate(figure_response(req), req)
    assert decision.status == "passed", decision.issues
    assert decision.corrections["figures"] == [{**original[0], "role": "solution"}]
    assert req["candidate"]["figures"] == original
    assert decision.result["content_checks"]["figure_correspondence"] == "matched"
    assert decision.checks["figure_correspondence"]["status"] == "passed"
    [audit] = decision.result["applied_corrections"]
    assert audit["before"] == [{"figure_id": "f1", "role": "stem", "option_label": None}]
    assert audit["after"] == [{"figure_id": "f1", "role": "solution", "option_label": None}]
    assert "artifact_id" not in str(audit) and "/api/" not in str(audit)


@pytest.mark.parametrize("extra", ["path", "artifact_id", "sha256", "url"])
def test_figure_patch_cannot_supply_asset_identity_or_storage(extra):
    req = figure_request()
    data = figure_response(req)
    data["corrections"][0]["value"][0][extra] = "attacker-value"
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


@pytest.mark.parametrize("variant", ["new_id", "missing_ref", "duplicate", "solution_option", "bad_label"])
def test_invalid_figure_mapping_cannot_be_saved(variant):
    req = figure_request()
    data = figure_response(req)
    value = data["corrections"][0]["value"]
    if variant == "new_id":
        value[0]["figure_id"] = "f-other"
    elif variant == "missing_ref":
        value.clear()
    elif variant == "duplicate":
        value.append(dict(value[0]))
    elif variant == "solution_option":
        value[0]["option_label"] = "A"
    else:
        value[0].update(role="stem", option_label="I")
    try:
        decision = evaluate(data, req)
    except ReviewFailure:
        return
    assert "figures" not in decision.corrections and decision.status != "passed"


def test_figure_unavailable_binding_is_explicitly_blocked_not_guessed():
    req = figure_request()
    req["bundle"]["figure_assets"][0]["artifact_id"] = "different-asset"
    decision = evaluate(figure_response(req), req)
    assert decision.status == "needs_review" and "figures" not in decision.corrections
    assert any(row["status"] == "blocked" and row["message"] for row in decision.result["repair_outcomes"])


def test_options_and_figure_label_are_validated_together_after_repair():
    req = figure_request(options={"options": [{"label": "B", "text": ""}]})
    data = figure_response(req, role="stem", label="A")
    data["field_checks"]["options_json"] = "incorrect"
    data["corrections"].append(correction("options_json", {"options": [{"label": "A", "text": ""}]}))
    data["issues"].append(issue("options_json"))
    decision = evaluate(data, req, blockers=["option_figure_missing", "figure_binding_unresolved", "option_labels_incomplete"])
    assert decision.status == "passed", decision.issues
    assert decision.corrections["figures"][0]["option_label"] == "A"
    assert decision.corrections["options_json"] == {"options": [{"label": "A", "text": ""}]}
    assert {row["field"] for row in decision.result["applied_corrections"]} == {"figures", "options_json"}


def test_unknown_gate_survives_a_successful_field_repair():
    req = request()
    data = bad_stem(req)
    data["corrections"] = [correction("stem_text", "求 x 的值（x>0）。")]
    decision = evaluate(data, req, blockers=["unknown_structural_issue"])
    assert decision.status == "needs_review" and decision.corrections
    assert {"code": "ai_review_structural_gate", "message": "题目结构或来源材料仍有疑问，请对照原图核对"} in decision.issues


def test_real_material_gate_blocks_even_a_confirmed_correction():
    req = request()
    data = bad_stem(req)
    data["corrections"] = [correction("stem_text", "求 x 的值（x>0）。")]
    decision = evaluate(data, req, blockers=["source_crop_incomplete"])
    assert decision.status == "needs_review" and decision.corrections == {}
    assert decision.result["repair_outcomes"][0]["status"] == "blocked"
    assert {"code": "ai_review_structural_gate", "message": "原图裁剪不完整，请检查是否截断题目"} in decision.issues


def test_missing_image_coverage_rejects_otherwise_correct_repair():
    req = figure_request()
    data = figure_response(req)
    data["inspected_image_ids"] = ["part:p1"]
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_generation_and_wrong_schema_are_not_a_repair():
    req = request()
    data = response(req)
    data["generated_content"] = {"answer": "C"}
    with pytest.raises(ReviewFailure):
        evaluate(data, req)
    with pytest.raises(ReviewFailure):
        evaluate(_v4(req), req)


def test_explicit_content_issue_link_is_cleared_only_after_actual_repair():
    req = figure_request()
    data = figure_response(req)
    data["issues"] = [issue("figure_correspondence", resolved_by=["figures"])]
    decision = evaluate(data, req, blockers=["figure_binding_unresolved"])
    assert decision.status == "passed", decision.issues
    assert decision.result["issues"] == []
    assert decision.result["content_checks"]["figure_correspondence"] == "matched"
    assert decision.checks["figure_correspondence"]["status"] == "passed"
    assert decision.response["issues"][0]["resolved_by"] == ["figures"]


def test_explicit_content_issue_link_survives_when_the_correction_is_blocked():
    req = figure_request()
    req["bundle"]["figure_assets"][0]["artifact_id"] = "different-asset"
    data = figure_response(req)
    data["issues"] = [issue("figure_correspondence", resolved_by=["figures"])]
    decision = evaluate(data, req)
    assert decision.status == "needs_review" and "figures" not in decision.corrections
    assert decision.result["issues"][0]["field"] == "figure_correspondence"
    assert decision.checks["figure_correspondence"]["status"] != "passed"


@pytest.mark.parametrize("variant", ["missing_link", "missing_correction", "duplicate", "uncertain_link", "wrong_direct_field"])
def test_invalid_or_unrelated_issue_link_cannot_hide_an_error(variant):
    req = figure_request()
    data = figure_response(req)
    data["issues"] = [issue("figure_correspondence", resolved_by=["figures"])]
    if variant == "missing_link":
        data["issues"][0].pop("resolved_by")
    elif variant == "missing_correction":
        data["issues"][0]["resolved_by"] = ["options_json"]
    elif variant == "duplicate":
        data["issues"][0]["resolved_by"] = ["figures", "figures"]
    elif variant == "uncertain_link":
        data["issues"][0]["certainty"] = "uncertain"
        data["unresolved"] = [unresolved("figure_correspondence", "ambiguous")]
    else:
        data["issues"][0]["field"] = "solution_text"
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_successful_linked_repair_does_not_clear_an_independent_uncertainty():
    req = figure_request()
    data = figure_response(req)
    data["field_checks"]["answer_text"] = "uncertain"
    data["source_content"]["answer"] = "uncertain"
    data["issues"] = [issue("figure_correspondence", resolved_by=["figures"]),
                      issue("answer_text", certainty="uncertain")]
    data["unresolved"] = [unresolved("answer_text", "ambiguous")]
    decision = evaluate(data, req)
    assert decision.status == "needs_review" and "figures" in decision.corrections
    assert [entry["field"] for entry in decision.result["issues"]] == ["answer_text"]
    assert decision.result["content_checks"]["figure_correspondence"] == "matched"
    assert any(row["status"] == "unresolved" for row in decision.result["repair_outcomes"])


@pytest.mark.parametrize("blocked_asset", [False, True])
def test_multi_field_link_requires_every_actual_repair(blocked_asset):
    req = figure_request()
    if blocked_asset:
        req["bundle"]["figure_assets"][0]["artifact_id"] = "different-asset"
    data = figure_response(req)
    data["field_checks"]["stem_text"] = "incorrect"
    data["content_checks"]["transcription"] = "needs_correction"
    data["corrections"].append(correction("stem_text", "补回原文的题干。"))
    data["issues"] = [issue("figures"), issue("transcription", resolved_by=["stem_text", "figures"])]
    decision = evaluate(data, req)
    assert "stem_text" in decision.corrections
    assert bool(decision.result["issues"]) == blocked_asset
    assert decision.status == ("needs_review" if blocked_asset else "passed")


def test_unknown_issue_domain_is_not_erased_by_a_valid_link():
    req = figure_request()
    data = figure_response(req)
    data["issues"] = [issue("figures"), issue("unrecognized_check", resolved_by=["figures"])]
    decision = evaluate(data, req)
    assert "figures" in decision.corrections and decision.status == "needs_review"
    assert decision.result["issues"][0]["field"] == "unrecognized_check"


@pytest.mark.parametrize("field,value", [("answer", "A"), ("solution", "原图解析正文"), ("notes", "【标注】原文")])
def test_source_presence_enums_never_accept_actual_content(field, value):
    req = request()
    data = response(req)
    data["source_content"][field] = value
    with pytest.raises(ReviewFailure):
        evaluate(data, req)


def test_v4_issue_only_saved_semantics_remain_compatible():
    req = _v4_request()
    data = _v4(req)
    data["field_checks"]["stem_text"] = "incorrect"
    data["content_checks"]["transcription"] = "needs_correction"
    data["issues"] = [issue()]
    decision = evaluate(data, req)
    assert decision.status == "needs_review" and decision.corrections == {}


# --------------------------------------------------------- 文字选项门禁消解


_OPTION_GATE_CODES = {
    "option_identity_invalid",
    "option_labels_incomplete",
    "option_prefix_unresolved",
    "option_labels_unresolved",
}


def _option_gate_sample():
    candidate = {
        "stem_text": "其中正确的命题个数是（）．",
        "question_type": "choice",
        "figures": [],
        "options_json": [{"label": x, "text": f"{i}个"} for i, x in enumerate("ABCD")],
    }
    result = {
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
        },
        "field_checks": {"options_json": "ok", "stem_text": "ok"},
    }
    return candidate, result


def test_already_repaired_content_can_clear_stale_option_flags_without_new_correction():
    candidate, result = _option_gate_sample()
    resolved = resolved_problem_codes(result, candidate, {}, bundle={}, images=[])
    assert _OPTION_GATE_CODES <= resolved
    assert (
        not {
            "option_figure_missing",
            "figure_binding_unresolved",
            "text_binding_unresolved",
        }
        & resolved
    )


def test_same_round_confirmed_stem_and_options_corrections_can_clear_prefix():
    candidate, result = _option_gate_sample()
    result["field_checks"].update(stem_text="missing", options_json="missing")
    result["content_checks"]["transcription"] = "mismatched"
    corrections = {name: candidate[name] for name in ("stem_text", "options_json")}
    assert _OPTION_GATE_CODES <= resolved_problem_codes(result, candidate, corrections, bundle={}, images=[])
    corrections.pop("stem_text")
    assert "option_prefix_unresolved" not in resolved_problem_codes(result, candidate, corrections, bundle={}, images=[])


@pytest.mark.parametrize(
    "case",
    [
        "incomplete_source",
        "unchecked_options",
        "missing_a",
        "duplicate",
        "unconfirmed_stem",
        "missing_stem",
    ],
)
def test_gate_does_not_clear_on_insufficient_evidence(case):
    candidate, result = _option_gate_sample()
    if case == "incomplete_source":
        result["content_checks"]["source_completeness"] = "incomplete"
    elif case == "unchecked_options":
        result["field_checks"]["options_json"] = "incorrect"
    elif case == "missing_a":
        candidate["options_json"].pop(0)
    elif case == "duplicate":
        candidate["options_json"][1]["label"] = "A"
    elif case == "unconfirmed_stem":
        result["field_checks"]["stem_text"] = "incorrect"
    else:
        candidate["stem_text"] = ""
    resolved = resolved_problem_codes(result, candidate, {}, bundle={}, images=[])
    if case in {"unconfirmed_stem", "missing_stem"}:
        assert "option_prefix_unresolved" not in resolved
    else:
        assert not _OPTION_GATE_CODES & resolved
