"""学情批改的无网络契约测试。"""

import json

import pymupdf
import pytest

from app.schemas.learning_grading import GradeEdit
from app.services.learning_grading import _apply_edit
from app.services.learning_grading_rules import grade_items
from app.services.learning_vision import _parse_response, render_pages
from app.utils.errors import BusinessError

ITEM = {
    "key": None, "number": "1", "kind": "fill_blank", "stem": "1/4 + 1/4 等于几？",
    "answer": "0.5", "reference": "1/2", "full_score": 4, "score": 4, "status": "correct",
    "diagnosis": "分数与小数等价", "advice": "代回验算", "knowledge": ["分数加法"], "page": 1,
}
QUESTION = {
    "key": "q1", "number": "1", "kind": "fill_blank", "stem": ITEM["stem"],
    "reference": r"$\frac{1}{2}$", "knowledge": ["分数运算"],
}


def test_align_by_occurrence_and_preserve_missing_questions():
    more = {**QUESTION, "key": "q2", "number": "2"}
    first, second = grade_items([QUESTION, more], [{**ITEM, "key": "q2", "number": "2"}], 1)
    assert first.score is None and first.status == "uncertain"
    assert second.source == "rule" and second.score == 4
    assert second.knowledge == QUESTION["knowledge"] and second.knowledge_source == "paper"
    assert second.reference == QUESTION["reference"] and second.reference_source == "paper"
    for bad in ([ITEM], [{**ITEM, "key": "q1"}] * 2):
        with pytest.raises(BusinessError):
            grade_items([QUESTION], bad, 1)


@pytest.mark.parametrize("change", [
    {"kind": "choice", "answer": "A", "reference": "AB"},
    {"answer": "0.4"}, {"status": "incorrect"}, {"page": None}, {"status": "uncertain"},
    {"answer": None, "status": "blank", "score": 0},
])
def test_ambiguous_or_conflicting_marks_never_confirmed(change):
    question = {**QUESTION, **{key: value for key, value in change.items() if key in ("kind", "reference")}}
    row, = grade_items([question], [{**ITEM, "key": "q1", **change}], 1)
    assert row.source == "review" and row.score is None and row.status == "uncertain"


def test_model_only_references_are_labeled_and_replaced_answers_invalidate_diagnosis():
    question = {**QUESTION, "knowledge": [], "reference": None}
    row, = grade_items([question], [{**ITEM, "key": "q1"}], 1)
    assert row.reference_source == row.knowledge_source == row.source == "model"
    assert "模型推导" in row.diagnosis
    with_figure, = grade_items([{**question, "requires_figure": True}], [{**ITEM, "key": "q1"}], 1)
    assert with_figure.source == "review" and with_figure.score is None
    edit = GradeEdit(index=0, full_score=4, answer="0.6", manual_score=None, note=None)
    changed = _apply_edit(row, edit)
    assert changed.score is None and changed.source == "review" and changed.diagnosis != row.diagnosis
    corrected = _apply_edit(changed, edit.model_copy(update={"manual_score": 0, "note": "核实后给零分"}))
    assert corrected.score == 0 and corrected.source == "manual"
    cleared = _apply_edit(corrected, edit.model_copy(update={"note": corrected.diagnosis}))
    assert cleared.source == "review" and cleared.score is None and "给零分" not in cleared.diagnosis


def test_strict_model_output_and_page_bounds():
    def payload(records, finish="stop"):
        content = json.dumps({"items": records})
        return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}

    assert _parse_response(payload([ITEM]), [], 1) == [ITEM]
    for data in (payload([]), payload([ITEM, ITEM]), payload([ITEM], "length"),
                 payload([{**ITEM, "score": 5}]), payload([{**ITEM, "source": "manual"}]),
                 payload([{**ITEM, "score": True}]), payload([{**ITEM, "page": 2}])):
        with pytest.raises(BusinessError):
            _parse_response(data, [], 1)


def test_local_preprocessing_pdf_and_images():
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((70, 50), "1. 3+5=8")
        for ext, mime in (("png", "image/png"), ("jpeg", "image/jpeg")):
            raw = page.get_pixmap().tobytes(ext)
            assert render_pages(raw, mime)[0].startswith("data:image/jpeg;base64,")
            with pytest.raises(BusinessError):
                render_pages(raw[:-10], mime)
        doc.new_page()
        assert len(render_pages(doc.tobytes(), "application/pdf")) == 2
        for _ in range(11):
            doc.new_page()
        with pytest.raises(BusinessError):
            render_pages(doc.tobytes(), "application/pdf")


async def test_vision_calls_only_primary_without_internal_metadata(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from app.services import learning_vision
    from app.services.imports.llm_question_split import SplitModelCall

    model = SplitModelCall(
        binding_id=uuid4(), config_version=1, api_url="https://local.invalid", api_key="dummy",
        api_style="chat_completions", custom_headers={}, model_name="offline", temperature=0, top_p=1,
        max_output_tokens=1024, timeout_seconds=60, max_attempts=3, max_input_chars=50000,
        response_format="json_object", api_path="/chat/completions",
    )
    monkeypatch.setattr(learning_vision, "_load_model", lambda: model)
    gateway = AsyncMock()
    gateway.chat.side_effect = TimeoutError()
    monkeypatch.setattr(learning_vision, "get_model_http_gateway", lambda: gateway)
    with pytest.raises(BusinessError) as failed:
        await learning_vision.analyze_sheet(["data:image/jpeg;base64,b2ZmbGluZQ=="], [
            {**QUESTION, "options": None, "_revision": "internal-only"},
        ])
    assert "超时" in failed.value.message
    gateway.chat.assert_awaited_once()
    kwargs = gateway.chat.await_args.kwargs
    assert not kwargs["context"].allow_fallback
    assert "internal-only" not in str(kwargs["messages"])
