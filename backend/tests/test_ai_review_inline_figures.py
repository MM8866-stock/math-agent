"""题组内联图片选项：送审投影为 figure:<id>，审核修正确定性还原为受控路径。"""
import pytest

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_figure_safety import (
    FigureBindingError, bound_figures, project_inline_figures, restore_inline_figures,
)
from tests.test_transcription_v5_contract import figure_request
from tests.test_transcription_v7_contract import repair, wire

PATH = "/api/v1/imports/job/question-source-bundles/q0001/figures/f1"


def _request(stem=f"62. Which picture?\nA. ![]({PATH})\nB. walrus"):
    req = figure_request()
    req["candidate"]["stem_text"] = stem
    return req


def test_project_and_restore_inline_figures_round_trip():
    req = _request()
    bindings = bound_figures(req["candidate"], req["bundle"], req["images"])
    stem = req["candidate"]["stem_text"] + "\n![](/api/v1/other/figures/x)"
    projected = project_inline_figures(stem, bindings)
    assert "A. ![](figure:f1)" in projected
    assert "![](/api/v1/other/figures/x)" in projected
    assert restore_inline_figures(projected, bindings) == stem


def test_restore_rejects_unknown_figure_token():
    req = _request()
    bindings = bound_figures(req["candidate"], req["bundle"], req["images"])
    with pytest.raises(FigureBindingError):
        restore_inline_figures("A. ![](figure:q0018-f0099)", bindings)


def test_stem_correction_with_figure_tokens_is_restored_before_apply():
    req = _request()
    data = wire(req)
    data["fields"]["stem_text"] = repair("62. Which picture best?\nA. ![](figure:f1)\nB. walrus")
    decision = evaluate_response(data, req, blockers=[])
    assert decision.corrections["stem_text"] == f"62. Which picture best?\nA. ![]({PATH})\nB. walrus"


@pytest.mark.parametrize("value", [
    "62. Which picture?\nA. ![](figure:f9)\nB. walrus",
    "62. Which picture?\nA. seal\nB. walrus",
])
def test_stem_correction_cannot_invent_or_drop_inline_figures(value):
    req = _request()
    data = wire(req)
    data["fields"]["stem_text"] = repair(value)
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"
