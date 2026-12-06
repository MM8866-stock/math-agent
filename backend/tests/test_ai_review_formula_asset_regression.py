"""公式图片不等于题目配图；真实或未知图片仍受完整性门禁保护。"""
import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from tests.test_transcription_v4_contract import _request, _v4
from tests.test_transcription_v5_contract import request as v5_request, response as v5_response
from tests.test_transcription_v6_contract import request as v6_request, response as v6_response


def _asset(req, figure_id, kind):
    sha = ("a" if kind == "formula_asset" else "b") * 64
    req["bundle"]["figure_assets"].append({
        "figure_id": figure_id, "source_part_id": "p1", "kind": kind, "sha256": sha,
    })
    req["images"].append({
        "image_id": f"figure:{figure_id}", "role": "figure:p1", "sha256": sha,
        "mime_type": "image/png",
    })


def _case(version):
    req = {4: _request, 5: v5_request, 6: v6_request}[version]()
    req["source_context"]["pipeline_version"] = "zjw-question-llm-v1"
    _asset(req, "formula-1", "formula_asset")
    data = {4: _v4, 5: v5_response, 6: v6_response}[version](req)
    return req, data


@pytest.mark.parametrize("version", [4, 5, 6])
def test_formula_only_source_can_have_no_candidate_figure(version):
    req, data = _case(version)
    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "passed"
    assert decision.corrections == {}


@pytest.mark.parametrize("kind", ["content_asset", "unknown", None])
def test_real_or_unknown_assets_never_treated_as_formula(kind):
    req, _ = _case(6)
    _asset(req, "unknown-figure", kind)
    data = v6_response(req)
    with pytest.raises(ReviewFailure):
        evaluate_response(data, req, blockers=[])


def test_pdf_legacy_untyped_asset_still_requires_figure():
    req, _ = _case(6)
    req["source_context"]["pipeline_version"] = "mineru-region-v1"
    req["bundle"]["figure_assets"][0].pop("kind")
    data = v6_response(req)
    with pytest.raises(ReviewFailure):
        evaluate_response(data, req, blockers=[])


def test_pdf_formula_kind_is_not_automatically_exempted():
    req, _ = _case(6)
    req["source_context"]["pipeline_version"] = "mineru-region-v1"
    with pytest.raises(ReviewFailure):
        evaluate_response(v6_response(req), req, blockers=[])


@pytest.mark.parametrize("change", ["digest", "role", "duplicate_asset", "duplicate_image"])
def test_formula_exemption_requires_unique_matching_identity(change):
    req, _ = _case(6)
    if change == "digest":
        req["images"][-1]["sha256"] = "f" * 64
    elif change == "role":
        req["images"][-1]["role"] = "figure:other"
    elif change == "duplicate_asset":
        req["bundle"]["figure_assets"].append(dict(req["bundle"]["figure_assets"][0]))
    else:
        req["images"].append(dict(req["images"][-1]))
    with pytest.raises(ReviewFailure):
        evaluate_response(v6_response(req), req, blockers=[])


def test_unmatched_figure_role_is_not_exempted():
    req, _ = _case(6)
    req["images"].append({"image_id": "figure:unlisted", "role": "figure:p1", "sha256": "c" * 64})
    data = v6_response(req)
    with pytest.raises(ReviewFailure):
        evaluate_response(data, req, blockers=[])


def test_formula_image_must_still_be_inspected():
    req, data = _case(6)
    data["inspected_image_ids"] = ["part:p1"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_image_coverage"


def test_formula_assets_do_not_prevent_explicit_options_identity_confirmation():
    req, _ = _case(6)
    req["candidate"].update(question_type="choice", options_json={
        "options": [{"label": label, "text": f"选项{label}"} for label in "ABCD"]
    })
    data = v6_response(req)
    data["field_checks"]["options_json"] = "ok"
    result = evaluate_response(data, req, blockers=["option_labels_incomplete"])
    assert result.status == "passed", result.issues


def test_candidate_figure_itself_cannot_be_declared_not_applicable():
    req, data = _case(6)
    req["candidate"]["figures"] = [{"artifact_id": "figure-artifact", "role": "stem"}]
    with pytest.raises(ReviewFailure):
        evaluate_response(data, req, blockers=[])
