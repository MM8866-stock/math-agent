"""公式图片不等于题目配图；真实或未知图片仍受完整性门禁保护。"""
import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_figure_safety import VERIFIED_FORMULA_IMAGES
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


@pytest.mark.parametrize("change", ["kind_content", "kind_unknown", "bad_digest", "no_parent_part", "no_verification"])
def test_omitted_formula_evidence_cannot_exempt_other_assets_or_unverified_omissions(change):
    req, _ = _case(6)
    req["bundle"]["source_type"] = "zjw_question"
    asset = req["bundle"]["figure_assets"][0]
    manifest = req["images"].pop()
    req["bundle"][VERIFIED_FORMULA_IMAGES] = [manifest]
    assert evaluate_response(v6_response(req), req, blockers=[]).status == "passed"
    if change == "kind_content":
        asset["kind"] = "content_asset"
    elif change == "kind_unknown":
        asset["kind"] = "unknown"
    elif change == "bad_digest":
        manifest["sha256"] = "f" * 64
    elif change == "no_parent_part":
        asset["source_part_id"] = "other"
        manifest["role"] = "figure:other"
    else:
        del req["bundle"][VERIFIED_FORMULA_IMAGES]
    with pytest.raises(ReviewFailure):
        evaluate_response(v6_response(req), req, blockers=[])


def test_omitted_formula_resource_does_not_count_as_double_vision_confirmation():
    req, _ = _case(6)
    req["bundle"]["source_type"] = "zjw_question"
    req["bundle"][VERIFIED_FORMULA_IMAGES] = [req["images"].pop()]
    req["bundle"]["extract_asset_decisions"] = [{"figure_id": "formula-1", "kind": "formula", "transcription": "x"}]
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["formula-1"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"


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


def test_zjw_content_asset_formula_passes_with_double_vision_confirmation():
    """主识别声明为 formula 且独立 AI 审核看图后在 confirmed_formula_figure_ids 双重确认时可放行并消解门禁。"""
    req, _ = _case(6)
    _asset(req, "inline-formula-1", "content_asset")
    req["bundle"]["extract_asset_decisions"] = [
        {"figure_id": "inline-formula-1", "kind": "formula", "transcription": "\\alpha"}
    ]
    # 公式必须真实转写进最终正文，双视觉确认才允许消解 content_asset_formula_unconfirmed。
    req["candidate"]["stem_text"] = "已知 $\\alpha = 1$，求 $x$ 的值。"
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["inline-formula-1"]
    decision = evaluate_response(data, req, blockers=["content_asset_formula_unconfirmed"])
    assert decision.status == "passed", decision.issues
    assert decision.result["confirmed_formula_figure_ids"] == ["inline-formula-1"]
    assert "content_asset_formula_unconfirmed" not in {item["code"] for item in decision.issues}


def test_confirmed_formula_missing_from_candidate_text_blocks_auto_pass():
    """即使主识别与 AI 审核同时确认 figure_id，正文里找不到该公式也必须阻断自动通过。"""
    req, _ = _case(6)
    _asset(req, "inline-formula-1", "content_asset")
    req["bundle"]["extract_asset_decisions"] = [
        {"figure_id": "inline-formula-1", "kind": "formula", "transcription": "\\alpha"}
    ]
    req["candidate"]["stem_text"] = "求 $x$ 的值。"
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["inline-formula-1"]
    decision = evaluate_response(data, req, blockers=["content_asset_formula_unconfirmed"])
    assert decision.status == "needs_review"
    codes = {item["code"] for item in decision.issues}
    assert "ai_review_formula_transcription_missing" in codes
    assert any(item["message"].endswith("inline-formula-1") for item in decision.issues
               if item["code"] == "ai_review_formula_transcription_missing")



def test_extract_formula_without_ai_review_confirmation_remains_blocked():
    """主识别声称某张 content_asset 是公式但独立 AI 审核拒绝确认时，必须继续阻断。"""
    req, _ = _case(6)
    _asset(req, "real-diagram-1", "content_asset")
    req["bundle"]["extract_asset_decisions"] = [
        {"figure_id": "real-diagram-1", "kind": "formula", "transcription": "P-ABCD"}
    ]
    data = v6_response(req)
    # 审核模型未确认该图是纯公式 -> figures=not_applicable 仍触发校验拒绝
    with pytest.raises(ReviewFailure):
        evaluate_response(data, req, blockers=["content_asset_formula_unconfirmed"])


def test_ai_review_cannot_confirm_undeclared_or_bound_or_non_zjw_content_asset():
    """AI 审核不得单方面豁免主识别未声明为 formula、已绑定配图或非组卷网来源的图片。"""
    # 1) 未在 extract_asset_decisions 声明
    req, _ = _case(6)
    _asset(req, "undeclared-1", "content_asset")
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["undeclared-1"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"

    # 2) 已绑定在 candidate.figures 中
    req, _ = _case(6)
    _asset(req, "bound-1", "content_asset")
    req["bundle"]["figure_assets"][-1]["artifact_id"] = "art-bound-1"
    req["bundle"]["extract_asset_decisions"] = [
        {"figure_id": "bound-1", "kind": "formula", "transcription": "x"}
    ]
    req["candidate"]["figures"] = [{"artifact_id": "art-bound-1", "figure_id": "bound-1", "role": "stem"}]
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["bound-1"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"

    # 3) 非组卷网流水线
    req, _ = _case(6)
    req["source_context"]["pipeline_version"] = "mineru-region-v1"
    _asset(req, "pdf-img-1", "content_asset")
    req["bundle"]["extract_asset_decisions"] = [
        {"figure_id": "pdf-img-1", "kind": "formula", "transcription": "x"}
    ]
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["pdf-img-1"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"


def test_confirmed_content_formula_must_still_be_inspected():
    """双重确认的 content_asset 公式图同样必须在 inspected_image_ids 中完整覆盖。"""
    req, _ = _case(6)
    _asset(req, "inline-formula-2", "content_asset")
    req["bundle"]["extract_asset_decisions"] = [
        {"figure_id": "inline-formula-2", "kind": "formula", "transcription": "S=\\frac{\\pi}{4}lh"}
    ]
    data = v6_response(req)
    data["confirmed_formula_figure_ids"] = ["inline-formula-2"]
    data["inspected_image_ids"] = [iid for iid in data["inspected_image_ids"] if iid != "figure:inline-formula-2"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_image_coverage"


def test_transcription_v6_omits_empty_confirmed_formula_ids_for_replay_compatibility():
    """历史 transcription-v6 审核结果不含 confirmed_formula_figure_ids 键，空列表时不写入以保重放兼容。"""
    req, _ = _case(6)
    data = v6_response(req)
    data.pop("confirmed_formula_figure_ids", None)
    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "passed"
    assert "confirmed_formula_figure_ids" not in decision.result

