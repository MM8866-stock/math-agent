"""导入来源版本在冻结、识别结果与自动审核之间的约束。"""

from types import SimpleNamespace

import pytest

from app.api.imports import ZjwBatchRequest
from app.services.imports.recognition import recognition_fields
from app.services.imports.stages.extract import validate_visual_result
from app.services.questions.automatic_review import automatic_candidate_problem


PARTS = [
    {"part_id": "question", "role": "question", "page_no": 1},
    {"part_id": "answer", "role": "answer", "page_no": 1},
    {"part_id": "solution", "role": "solution", "page_no": 1},
]


def bundle(answer_state="selected", solution_state="selected"):
    return {
        "question_key": "q1", "question_no": "1", "bundle_hash": "ab" * 32,
        "answer_state": answer_state, "solution_state": solution_state,
        "parts": PARTS, "figure_assets": [],
    }


def raw(answer="", solution="", answer_refs=None, solution_refs=None):
    return {
        "question_key": "q1", "question_no": "1", "stem_markdown": "求 x。",
        "answer": answer, "solution": solution, "options": [], "formulas": [],
        "figure_refs": [], "problems": [],
        "source_refs": {
            "stem_markdown": ["question"], "options": [], "formulas": [],
            "answer": answer_refs or [], "solution": solution_refs or [],
        },
    }


def problems(edition, *, source=None, result=None):
    return validate_visual_result(source or bundle(), result or raw(), source_order=1, source_edition=edition)["problems"]


def test_annotated_selected_source_missing_answer_or_solution_needs_review():
    assert problems("annotated") == ["answer_expected_missing", "solution_expected_missing"]
    assert problems("annotated", result=raw(answer="2", solution="步骤", answer_refs=["answer"], solution_refs=["solution"])) == []
    assert problems("annotated", result=raw(answer="2", solution="步骤")) == ["answer_source_ref_missing", "solution_source_ref_missing"]
    candidate = SimpleNamespace(split_evidence={"problems": ["answer_expected_missing"]}, hard_gate_failed=True)
    assert automatic_candidate_problem(candidate, SimpleNamespace(kind="new"), SimpleNamespace(kind="active")) == "recognition_requires_review"


def test_annotated_image_only_solution_counts_as_present():
    source = bundle()
    source["figure_assets"] = [{
        "figure_id": "f", "source_part_id": "solution", "artifact_id": "asset-1",
        "sha256": "ab" * 32, "path": "/api/v1/imports/job/figures/f",
    }]
    result = raw(answer="2", answer_refs=["answer"], solution_refs=["solution"])
    result["figure_refs"] = [{"figure_id": "f", "source_part_id": "solution", "role": "solution"}]
    assert problems("annotated", source=source, result=result) == []


def test_student_and_preexisting_jobs_do_not_require_answer_or_solution():
    assert problems("student") == []
    assert problems(None) == []
    assert problems("annotated", source=bundle("source_absent", "unknown")) == []
    assert problems("annotated", source=bundle("not_selected", "source_absent")) == ["answer_expected_missing"]


def test_source_edition_is_frozen_and_copied_across_pipelines():
    assert recognition_fields({"pipeline_version": "legacy_markdown", "source_edition": "student"})["source_edition"] == "student"
    region = {
        "pipeline_version": "region-v1", "recognition_mode": "vision_llm",
        "source_edition": "annotated",
    }
    assert recognition_fields(region)["source_edition"] == "annotated"
    mineru = {
        "pipeline_version": "mineru-region-v1", "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1", "source_edition": "student",
        "layout_binding": {}, "extract_binding": {}, "mineru_config": {}, "layout_config": {},
    }
    assert recognition_fields(mineru)["source_edition"] == "student"
    assert "source_edition" not in recognition_fields({"pipeline_version": "legacy_markdown"})


def test_zjw_request_validates_source_edition():
    assert ZjwBatchRequest(urls="https://zujuan.xkw.com/gzsx/shijuan/123p1.html", source_edition="student").source_edition == "student"
    with pytest.raises(ValueError):
        ZjwBatchRequest(urls="https://zujuan.xkw.com/gzsx/shijuan/123p1.html", source_edition="surprise")
