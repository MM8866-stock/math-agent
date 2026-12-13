"""只处理显式、可核验的题内锚点及教学原文；历史或失效声明必须退回分区。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.services.imports.ai_review_config import PDF_CONTENT_POLICY
from app.services.imports.ai_review_contract import evaluate_response
from app.services.imports.ai_review_native_schema import transcription_v7_native_schema
from app.services.questions.content_provenance import candidate_content_provenance, question_content_provenance
from app.services.questions.pdf_presentation import PDF_LINKS, current_presentation, resolve_presentation
from tests.test_ai_review_reprints import _request
from tests.test_composer_snapshots import FigureSpec, _capture, _seed, storage_root as _storage_root
from tests.test_transcription_v7_contract import wire

storage_root = _storage_root


def _proposal():
    req = _request()
    req["source_context"].update(presentation_policy=PDF_LINKS, content_consistency_policy=PDF_CONTENT_POLICY)
    req["candidate"].update(
        stem_text="（1）如图1，已知 $x+1$。 （2）仍用图1。",
        solution_text="由图1可知。连接辅助线，如图2。", notes_text="【分析】方法总结。",
    )
    raw = wire(req)
    raw["figure_anchors"] = [
        dict(field="stem_text", mode="place", figure_id="f1", label="图1", quote="（1）如图1，已知 $x+1$。", image_id="part:p1"),
        dict(field="stem_text", mode="cite", figure_id="f1", label="图1", quote="（2）仍用图1。", image_id="part:p1"),
        dict(field="solution_text", mode="cite", figure_id="f1", label="图1", quote="由图1可知。", image_id="part:p2"),
        dict(field="solution_text", mode="place", figure_id="f2", label="图2", quote="连接辅助线，如图2。", image_id="part:p2"),
    ]
    raw["teaching_sections"] = [dict(field="notes_text", kind="teaching", quote="【分析】方法总结。", image_id="part:p2")]
    return SimpleNamespace(**req["candidate"]), req, raw


def test_explicit_positions_survive_wire_publication_and_reuse_without_source_leakage():
    subject, request, raw = _proposal()
    decision = evaluate_response(raw, request, blockers=[])
    assert decision.status == "passed" and decision.corrections == {}
    layout = resolve_presentation(subject, request, decision.response)
    assert [row["artifact_id"] for row in layout["anchors"]] == (
        [subject.figures[0]["artifact_id"]] * 3 + [subject.figures[1]["artifact_id"]]
    )
    assert [row["mode"] for row in layout["anchors"]] == ["place", "cite", "cite", "place"]
    assert "image_id" not in str(layout) and "figure_id" not in str(layout)
    subject.split_evidence = {"content_provenance": {"presentation": layout}}
    subject.content_provenance = candidate_content_provenance(subject)
    assert question_content_provenance(subject)["presentation"] == layout
    subject.solution_text += "修订"
    assert "presentation" not in candidate_content_provenance(subject)
    assert "presentation" not in question_content_provenance(subject)
    assert "figure_anchors" not in transcription_v7_native_schema()["properties"]
    assert "figure_anchors" in transcription_v7_native_schema(presentation=True)["required"]


@pytest.mark.parametrize("case", [
    "changed_source", "wrong_image_id", "wrong_quote", "ambiguous", "formula", "table", "invented_label",
    "duplicate_place", "wrong_figure", "instructor_leak", "duplicate", "moved_note", "historical", "option",
])
def test_bad_or_ambiguous_declarations_never_move_or_hide_images(case):
    subject, request, raw = _proposal()
    first = raw["figure_anchors"][0]
    if case == "changed_source":
        request["images"][0]["sha256"] = "f" * 64
    elif case == "wrong_image_id":
        first["image_id"] = "part:absent"
    elif case == "wrong_quote":
        first["quote"] = "图1不存在"
    elif case == "ambiguous":
        first["quote"] = "图1"
    elif case == "formula":
        first.update(quote="x+", label=None)
    elif case == "table":
        subject.stem_text += "<table><tr><td>表内</td></tr></table>"
        first.update(quote="表内", label=None)
    elif case == "invented_label":
        first["label"] = "图3"
    elif case == "duplicate_place":
        raw["figure_anchors"][1]["mode"] = "place"
    elif case == "wrong_figure":
        first["figure_id"] = "other"
    elif case == "instructor_leak":
        first.update(figure_id="f2", label=None)
    elif case == "duplicate":
        subject.figures[1].update(duplicate_of=subject.figures[0]["artifact_id"])
    elif case == "moved_note":
        raw["teaching_sections"][0]["kind"] = "solution_step"
    elif case == "historical":
        request["source_context"].pop("presentation_policy")
    elif case == "option":
        subject.figures[0]["option_label"] = "A"
    before = deepcopy(subject)
    assert resolve_presentation(subject, request, raw) is None
    assert subject == before


@pytest.mark.parametrize("heading", ["知识点", "考点", "方法总结", "点睛", "易错点", "拓展", "标注", "分析"])
@pytest.mark.parametrize("kind,field", [("stem_condition", "stem_text"), ("solution_step", "solution_text"),
                                        ("teaching", "notes_text"), ("stem_note", "notes_text"), ("solution_note", "notes_text")])
def test_teaching_semantics_are_declared_by_model_not_title(heading, kind, field):
    subject, request, raw = _proposal()
    text = f"【{heading}】原文保留。"
    setattr(subject, field, text)
    raw["figure_anchors"] = []
    raw["teaching_sections"] = [dict(field=field, kind=kind, quote=text, image_id="part:p1")]
    layout = resolve_presentation(subject, request, raw)
    assert layout["sections"] == [dict(field=field, kind=kind, quote=text)]
    assert getattr(subject, field) == text
    layout["sections"][0]["quote"] = "被替换"
    assert current_presentation(subject, layout) is None


@pytest.mark.asyncio
async def test_capture_maps_explicit_links_to_copied_snapshot_assets(db_session, storage_root):
    seed = await _seed(db_session, storage_root, [FigureSpec(), FigureSpec(role="solution", mirror_role="solution")])
    question = seed.question
    _, request, raw = _proposal()
    for item, asset in zip(question.figures, request["bundle"]["figure_assets"], strict=True):
        asset["artifact_id"] = item["artifact_id"]
    raw["figure_anchors"] = [
        dict(field="stem_text", mode="place", figure_id="f1", label=None, quote=question.stem_text, image_id="part:p1"),
        dict(field="solution_text", mode="place", figure_id="f2", label=None, quote=question.solution_text, image_id="part:p2"),
    ]
    raw["teaching_sections"] = []
    layout = resolve_presentation(question, request, raw)
    assert layout
    question.content_provenance = {"presentation": layout}
    await db_session.flush()
    captured = await _capture(seed, db_session)
    saved = captured.payload["content_provenance"]["presentation"]
    assert "digest" not in saved
    assert [item["artifact_id"] for item in saved["anchors"]] == [str(f.id) for f in captured.figures]
    assert [item["artifact_id"] for item in layout["anchors"]] == [f["artifact_id"] for f in question.figures]
    assert not {item["artifact_id"] for item in saved["anchors"]} & {f["artifact_id"] for f in question.figures}


@pytest.mark.parametrize("label,quote", [
    ("图1", "如图10所示。"), (None, "如图1"), ("图1", "如图1"), (None, "10所示。"),
])
def test_full_label_boundaries_apply_even_without_an_explicit_label(label, quote):
    subject, request, raw = _proposal()
    subject.stem_text = "如图10所示。"
    raw["figure_anchors"] = [{**raw["figure_anchors"][0], "quote": quote, "label": label}]
    assert resolve_presentation(subject, request, raw) is None


def test_known_source_conflict_and_unexpected_stored_fields_are_not_projected():
    from app.services.questions.pdf_presentation import _digest

    subject, request, raw = _proposal()
    subject.split_evidence = {"source_refs": {"stem_markdown": ["p1"], "solution": ["p2"]}}
    layout = resolve_presentation(subject, request, raw)
    assert layout
    raw["figure_anchors"][0]["image_id"] = "part:p2"
    assert resolve_presentation(subject, request, raw) is None
    layout.pop("digest")
    layout["anchors"][0]["image_id"] = "不应公开"
    assert current_presentation(subject, {**layout, "digest": _digest(subject, layout)}) is None


def test_review_list_and_question_summary_never_include_original_answer_or_notes_quotes():
    from app.api.reviews import _review_item
    from app.models import CandidateStatus, QuestionQuality, QuestionType
    from app.services.questions.queries import serialize_question

    subject, request, raw = _proposal()
    subject.content_provenance = {"presentation": resolve_presentation(subject, request, raw)}
    subject.split_evidence = {"content_provenance": subject.content_provenance}
    subject.question_type = QuestionType.subjective
    subject.status = CandidateStatus.review_required
    subject.quality_status = QuestionQuality.provisional
    for key in ("id", "version", "question_no", "question_number", "subject", "stage", "grade", "difficulty_score",
                "knowledge_review_status", "knowledge_applicability", "difficulty_review_status",
                "difficulty_applicability", "difficulty_label", "created_at", "updated_at"):
        setattr(subject, key, None)
    assert question_content_provenance(subject)["presentation"]
    assert "presentation" not in serialize_question(subject, summary=True)["content_provenance"]
    item = _review_item(subject, SimpleNamespace(id=None, paper_title="测试"), None, None)
    assert "presentation" not in item["content_provenance"]
    assert "presentation" in subject.content_provenance


def test_nonempty_formula_index_cannot_be_discarded_and_formula_body_repair_needs_second_reader():
    from app.services.imports.ai_review_contract import ReviewFailure
    from app.services.imports.ai_review_resolution import verification_reasons
    from app.services.imports.ai_review_safeguards import build_verification_request

    subject, request, raw = _proposal()
    request["candidate"]["formulas"] = {"items": ["1-m=xy"]}
    raw = wire(request)
    proof = dict(image_ids=["part:p2"], observation="公式索引应与正文一致")
    raw["fields"]["formulas"] = dict(value=[], evidence=proof)
    with pytest.raises(ReviewFailure) as caught:
        evaluate_response(raw, request, blockers=[])
    assert "公式索引" in caught.value.diagnostic
    raw["fields"]["formulas"] = dict(value=["1-m=xy"], evidence=proof)
    with pytest.raises(ReviewFailure) as unwrapped:
        evaluate_response(raw, request, blockers=[])
    assert "match" in unwrapped.value.diagnostic
    raw["fields"]["formulas"] = dict(value=["1-m=2xy"], evidence=proof)
    index_only = evaluate_response(raw, request, blockers=[])
    assert verification_reasons(request, index_only) == ["formula_index_modified"]
    raw["fields"]["solution_text"] = dict(value=subject.solution_text + "$1-m=2xy$", evidence=proof)
    decision = evaluate_response(raw, request, blockers=[])
    assert decision.status == "passed"
    assert verification_reasons(request, decision) == ["formula_and_text_modified"]
    verify_req = build_verification_request(
        request, original=request["candidate"], corrections=decision.corrections,
        reasons=verification_reasons(request, decision),
    )
    assert "未加定界符" in verify_req["messages"][0]["content"]
    request["source_context"].pop("content_consistency_policy")
    assert verification_reasons(request, decision) == []
