"""学情批改的无网络契约测试。"""

import json
from uuid import uuid4

import pymupdf
import pytest

from app.schemas.learning_grading import GradeEdit
from app.services.learning_catalog import Catalog
from app.services.learning_grading import _apply_edit
from app.services.learning_grading_rules import grade_items
from app.services.learning_vision import _parse_response, render_pages
from app.utils.errors import BusinessError

ITEM = {
    "key": None, "number": "1", "kind": "fill_blank", "stem": "1/4 + 1/4 等于几？",
    "answer": "0.5", "reference": "1/2", "full_score": 4, "score": 4, "status": "correct",
    "diagnosis": "分数与小数等价", "advice": "代回验算", "knowledge_ids": ["hs.fraction.add"],
    "error_cause": None, "pitfall_ids": [], "page": 1,
}
QUESTION = {
    "key": "q1", "number": "1", "kind": "fill_blank", "stem": ITEM["stem"],
    "reference": r"$\frac{1}{2}$", "knowledge": ["分数运算"], "knowledge_ids": ["hs.fraction.op"],
}
CATALOG = Catalog(uuid4(), {"hs.fraction.add": "分数加法"}, {"hs.pitfalls.sign": "符号错误"})
WRONG = {**ITEM, "answer": "0.4", "score": 0, "status": "incorrect", "diagnosis": "通分出错",
         "advice": "先通分再相加", "error_cause": "calculation", "pitfall_ids": ["hs.pitfalls.sign"]}


def test_align_by_occurrence_and_preserve_missing_questions():
    more = {**QUESTION, "key": "q2", "number": "2"}
    first, second = grade_items([QUESTION, more], [{**ITEM, "key": "q2", "number": "2"}], 1, CATALOG)
    assert first.score is None and first.status == "uncertain"
    assert second.source == "rule" and second.score == 4
    assert second.knowledge == QUESTION["knowledge"] and second.knowledge_source == "paper"
    assert second.knowledge_ids == QUESTION["knowledge_ids"]
    assert second.reference == QUESTION["reference"] and second.reference_source == "paper"
    for bad in ([ITEM], [{**ITEM, "key": "q1"}] * 2):
        with pytest.raises(BusinessError):
            grade_items([QUESTION], bad, 1, CATALOG)


@pytest.mark.parametrize("change", [
    {"kind": "choice", "answer": "A", "reference": "AB"},
    {"answer": "0.4"}, {"status": "incorrect"}, {"page": None}, {"status": "uncertain"},
    {"answer": None, "status": "blank", "score": 0},
])
def test_ambiguous_or_conflicting_marks_never_confirmed(change):
    question = {**QUESTION, **{key: value for key, value in change.items() if key in ("kind", "reference")}}
    row, = grade_items([question], [{**ITEM, "key": "q1", **change}], 1, CATALOG)
    assert row.source == "review" and row.score is None and row.status == "uncertain"


def test_model_only_references_are_labeled_and_replaced_answers_invalidate_diagnosis():
    question = {**QUESTION, "knowledge": [], "reference": None}
    row, = grade_items([question], [{**ITEM, "key": "q1"}], 1, CATALOG)
    assert row.reference_source == row.knowledge_source == row.source == "model"
    assert (row.knowledge, row.knowledge_ids) == (["分数加法"], ["hs.fraction.add"])
    assert "模型推导" in row.diagnosis
    with_figure, = grade_items([{**question, "requires_figure": True}], [{**ITEM, "key": "q1"}], 1, CATALOG)
    assert with_figure.source == "review" and with_figure.score is None
    edit = GradeEdit(index=0, full_score=4, answer="0.6", manual_score=None, note=None)
    changed = _apply_edit(row, edit)
    assert changed.score is None and changed.source == "review" and changed.diagnosis != row.diagnosis
    with pytest.raises(BusinessError, match="选择错因"):
        _apply_edit(changed, edit.model_copy(update={"manual_score": 0, "note": "核实后给零分"}))
    corrected = _apply_edit(changed, edit.model_copy(
        update={"manual_score": 0, "note": "核实后给零分", "error_cause": "concept"}))
    assert (corrected.score, corrected.source, corrected.error_cause) == (0, "manual", "concept")
    cleared = _apply_edit(corrected, edit.model_copy(update={"note": corrected.diagnosis}))
    assert cleared.source == "review" and cleared.score is None and "给零分" not in cleared.diagnosis


def test_strict_model_output_and_page_bounds():
    def payload(records, finish="stop"):
        content = json.dumps({"items": records})
        return {"choices": [{"message": {"content": content}, "finish_reason": finish}]}

    assert _parse_response(payload([ITEM]), [], 1, CATALOG) == [ITEM]
    for data in (payload([]), payload([ITEM, ITEM]), payload([ITEM], "length"),
                 payload([{**ITEM, "score": 5}]), payload([{**ITEM, "source": "manual"}]),
                 payload([{**ITEM, "score": True}]), payload([{**ITEM, "page": 2}]),
                 payload([{**ITEM, "knowledge": ["分数加法"]}]),
                 payload([{**WRONG, "error_cause": "careless"}])):
        with pytest.raises(BusinessError):
            _parse_response(data, [], 1, CATALOG)
    # 待复核的题可以带模型建议的错因，交老师参考，不拒收整份。
    unsure = {**WRONG, "score": None, "status": "uncertain"}
    assert _parse_response(payload([unsure]), [], 1, CATALOG) == [unsure]
    kept, = grade_items([], [unsure], 1, CATALOG)
    assert (kept.source, kept.error_cause, kept.pitfalls) == ("review", "calculation", ["符号错误"])
    for outside in ({"knowledge_ids": ["hs.unknown"]}, {"pitfall_ids": ["hs.pitfalls.unknown"]}):
        with pytest.raises(BusinessError, match="知识目录之外"):
            _parse_response(payload([{**WRONG, **outside}]), [], 1, CATALOG)


def test_error_causes_come_from_model_and_teacher():
    row, = grade_items([], [WRONG], 1, CATALOG)
    assert (row.status, row.error_cause, row.pitfalls) == ("incorrect", "calculation", ["符号错误"])
    missing, = grade_items([], [{**WRONG, "error_cause": None, "pitfall_ids": []}], 1, CATALOG)
    assert missing.source == "review" and "错因" in missing.diagnosis
    # 老师判对时错因与易错点一并清除，判为部分对时必须给错因。
    edit = GradeEdit(index=0, full_score=4, answer="0.4", manual_score=4, note=None, error_cause="reading")
    assert _apply_edit(row, edit).error_cause is None and _apply_edit(row, edit).pitfalls == []
    partial = _apply_edit(row, edit.model_copy(update={"manual_score": 2}))
    assert (partial.status, partial.error_cause, partial.pitfalls) == ("partial", "reading", ["符号错误"])
    # 只改错因时不改变判分来源。
    recaused = _apply_edit(row, edit.model_copy(update={"manual_score": None, "error_cause": "method"}))
    assert (recaused.source, recaused.error_cause) == ("model", "method")
    # 标准卷客观题按规则判错时保留模型错因；老师改答案后规则判对，错因随之清除。
    ruled, = grade_items([QUESTION], [{**WRONG, "key": "q1"}], 1, CATALOG)
    assert (ruled.source, ruled.error_cause) == ("rule", "calculation")
    fixed = _apply_edit(ruled, edit.model_copy(update={"answer": "0.5", "manual_score": None}))
    assert (fixed.source, fixed.status, fixed.error_cause, fixed.pitfalls) == ("rule", "correct", None, [])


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
        ], CATALOG)
    assert "超时" in failed.value.message
    gateway.chat.assert_awaited_once()
    kwargs = gateway.chat.await_args.kwargs
    assert not kwargs["context"].allow_fallback
    assert "internal-only" not in str(kwargs["messages"])
    assert "hs.pitfalls.sign" in str(kwargs["messages"]) and "error_cause" in str(kwargs["messages"])


def test_unscored_homework_keeps_judgment_without_points():
    """作业通常不标分值：只要判定自洽，按对错出结果，不交复核；有分无满分仍交复核。"""
    unscored = [
        {**ITEM, "number": "1", "full_score": None, "score": None},
        {**WRONG, "number": "2", "full_score": None, "score": None},
        {**WRONG, "number": "3", "full_score": None, "score": None, "status": "partial"},
        {**ITEM, "number": "4", "full_score": None, "score": None, "answer": None, "status": "blank",
         "diagnosis": "未作答", "advice": "补做"},
    ]
    rows = grade_items([], unscored, 1, CATALOG)
    assert [(row.source, row.status, row.score) for row in rows] == [
        ("model", "correct", None), ("model", "incorrect", None), ("model", "partial", None), ("model", "blank", None)]
    conflicting, = grade_items([], [{**WRONG, "full_score": None, "score": 0}], 1, CATALOG)
    assert conflicting.source == "review"
    nocause, = grade_items([], [{**WRONG, "full_score": None, "score": None, "error_cause": None,
                                 "pitfall_ids": []}], 1, CATALOG)
    assert nocause.source == "review"


def test_cause_on_correct_or_blank_sends_only_that_item_to_review():
    """判对或空白却附错因，是单题自相矛盾：该题交复核，其余题照常出结果，不整份拒收。"""
    def payload(records):
        return {"choices": [{"message": {"content": json.dumps({"items": records})}, "finish_reason": "stop"}]}

    blank = {**ITEM, "number": "3", "answer": None, "score": 0, "status": "blank", "diagnosis": "未作答",
             "advice": "补做", "pitfall_ids": ["hs.pitfalls.sign"]}
    records = [{**ITEM, "error_cause": "calculation"}, {**WRONG, "number": "2"}, blank]
    rows = grade_items([], _parse_response(payload(records), [], 1, CATALOG), 1, CATALOG)
    assert [(row.number, row.source, row.status) for row in rows] == [
        ("1", "review", "uncertain"), ("2", "model", "incorrect"), ("3", "review", "uncertain")]
    assert "错因" in rows[0].diagnosis and rows[2].pitfalls == ["符号错误"]
