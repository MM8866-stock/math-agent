"""只拦确证的图文、选项和答案错误。人工审核和历史任务不套用新协议。"""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.models import CandidateStatus, QuestionType
from app.services.imports.layout_config import mineru_layout_config
from app.services.questions.automatic_review import (
    approve_automatically, automatic_candidate_problem, recorded_ai_system_decision, valid_system_decision,
)
from app.services.questions.publishing import PublishingError, _require_system_approval
from app.services.questions.review_consistency import automatic_content_issues, current_pdf_issue
from app.services.questions.source_review import approval_blockers, content_hash_of
from app.utils.errors import BusinessError
from tests.test_figure_role_only_edit import candidate

REFS = [
    {"artifact_id": f"a{i}", "figure_id": f"f{i}", "source_part_id": f"p{i}"}
    for i in (1, 2, 3)
]
FIGURES = [
    {"artifact_id": "a1", "role": "stem"},
    {"artifact_id": "a2", "role": "stem"},
    {"artifact_id": "a3", "role": "solution", "duplicate_of": "a1"},
]
OPTIONS = {"options": [{"label": "A", "text": "第一项"}, {"label": "C", "text": "另一项"}]}


@pytest.mark.parametrize("text", ["如图", "如图 3，解答见图 2", "三个小问：(1) (2) (3)",
                                  "如图，从 [[figure:f1]] 与 [[figure:f2]] 得证。", "/figures/a1", "configure:f99"])
def test_no_semantic_keyword_or_figure_count_gate(text):
    assert automatic_content_issues({"figures": FIGURES, "solution_text": text}, figure_refs=REFS) == []


@pytest.mark.parametrize(("key", "value"), [
    ("solution_text", "见figure:f3"), ("stem_text", "[[figure:missing]]"),
    ("answer_text", "![示意图](/api/v1/question-candidates/q1/figures/a3)"),
    ("options_json", {"options": [{"label": "A", "text": "figure_id=f99"}]}),
    ("notes_text", "见/figures/a4"), ("formulas", {"items": [{"figure_ids": ["f1", "f3"]}]}),
])
def test_invalid_or_excluded_explicit_reference_fails_closed(key, value):
    values = {"figures": FIGURES, key: value}
    assert automatic_content_issues(values, figure_refs=REFS) == ["figure_reference_invalid"]


def test_repeated_or_ambiguous_source_is_not_a_valid_reference():
    values = {"stem_text": "figure:f1", "figures": FIGURES}
    for refs in ([], REFS + [REFS[0]], [*REFS, {**REFS[0], "artifact_id": "other"}]):
        assert automatic_content_issues(values, figure_refs=refs) == ["figure_reference_invalid"]


def test_needs_independent_solution_figure_only_when_explicitly_confirmed():
    values = {"solution_text": "如图，连接两点即可。", "figures": FIGURES}
    assert automatic_content_issues(values, figure_refs=REFS) == []
    assert automatic_content_issues(values, figure_refs=REFS, auxiliary_required=True) == ["solution_figure_required"]
    values["figures"] = [FIGURES[0], {**FIGURES[1], "role": "solution"}]
    assert automatic_content_issues(values, figure_refs=REFS, auxiliary_required=True) == []


@pytest.mark.parametrize("answer", ["B", "ＡＤ", "B、C", "Ａ，Ｈ", "A; F", "D A", "Z"])
def test_reject_only_whole_choice_letters_outside_explicit_set(answer):
    values = {"question_type": QuestionType.choice, "options_json": OPTIONS, "answer_text": answer}
    assert automatic_content_issues(values, figure_refs=[]) == ["answer_option_invalid"]
    assert automatic_content_issues({**values, "question_type": "proof"}, figure_refs=[]) == []
    assert automatic_content_issues({**values, "options_json": ["甲", "乙"]}, figure_refs=[]) == []


@pytest.mark.parametrize("answer", ["AC", "Ａ，Ｃ", "C", "由 B 推出 A", "$B$", "A+B", "x", "A 或 B", "ABC=2", None])
def test_no_inference_from_formula_or_explanation(answer):
    values = {"question_type": "choice", "options_json": OPTIONS, "answer_text": answer}
    assert automatic_content_issues(values, figure_refs=[]) == []


@pytest.mark.parametrize("damage", [{"role": "solution"}, {"option_label": "B"}, {"artifact_id": "foreign"},
                                    {"duplicate_of": "a2"}, {"option_label": None}])
def test_option_requires_a_live_bound_source(damage):
    options = deepcopy(OPTIONS)
    options["options"][0]["text"] = ""
    image = {**FIGURES[0], "option_label": "A"}
    values = {"figures": [image, FIGURES[1]], "options_json": options}
    assert automatic_content_issues(values, figure_refs=REFS) == []
    image.update(damage)
    assert automatic_content_issues(values, figure_refs=REFS) == ["option_figure_invalid"]


def test_new_pdf_cannot_bypass_check_by_direct_approval_or_replay():
    job = SimpleNamespace(stage_inputs={"pipeline_version": "mineru-region-v1", "review_mode": "automatic",
                           "layout_config": mineru_layout_config(), "review_policy_snapshot": {"version": 1}})
    row = candidate()
    row.figures = None
    row.question_type, row.options_json, row.answer_text = QuestionType.choice, OPTIONS, "D"
    row.version = 4
    row.status = CandidateStatus.review_required
    row.split_evidence.pop("human_approval")
    row.split_evidence.pop("published_question_id")
    row.split_evidence["content_hash"] = content_hash_of(row)
    assert automatic_candidate_problem(row, SimpleNamespace(kind="new"), SimpleNamespace(kind="active"), job=job) == "answer_option_invalid"
    assert approval_blockers(row) == []  # 人可以核对原件并裁定，非人工审核硬门禁。
    with pytest.raises(BusinessError):
        approve_automatically(None, job, row, policy_version=1, embedding_version="test")
    row.status = CandidateStatus.approved
    approval = {"actor_role": "system", "policy": "rules-v1", "decision": "approve", "review_policy_version": 1,
                "bundle_hash": row.split_evidence["bundle_hash"], "content_hash": content_hash_of(row)}
    row.split_evidence["system_approval"] = approval
    assert not recorded_ai_system_decision(row, job)
    assert not valid_system_decision(row, job)
    with pytest.raises(PublishingError, match="requires manual review"):
        _require_system_approval(job, row, "active", approval)
    row.split_evidence["published_question_id"] = "published"
    assert not valid_system_decision(row, job)
    job.stage_inputs["layout_config"]["label_contract_version"] = "source-complete-v2"
    assert current_pdf_issue(row, job) is None
    assert valid_system_decision(row, job)


def test_ai_policy_frozen_independently_of_layout_and_legacy_replay():
    from app.services.imports.ai_review_config import PDF_CONTENT_POLICY

    job = SimpleNamespace(stage_inputs={"pipeline_version": "mineru-region-v1", "layout_config": mineru_layout_config(),
                                        "ai_review": {"response_schema": "question-ai-review-transcription-v7"}})
    row = candidate()
    row.solution_text = "[[figure:foreign]]"
    assert current_pdf_issue(row, job) is None
    job.stage_inputs["ai_review"]["content_consistency_policy"] = PDF_CONTENT_POLICY
    assert current_pdf_issue(row, job) == "figure_reference_invalid"
    row.split_evidence["source_type"] = "pdf_manual"
    assert current_pdf_issue(row, job) is None
    row.split_evidence.pop("source_type")
    job.stage_inputs["pipeline_version"] = "zjw-question-llm-v1"
    assert current_pdf_issue(row, job) is None
