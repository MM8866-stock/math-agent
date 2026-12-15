"""transcription-v6 消解 answer/solution_source_state_conflict 门禁的安全边界测试。"""
from __future__ import annotations

from copy import deepcopy

import pytest

from app.services.imports.ai_review_transcription_v6 import (
    TRANSCRIPTION_V6_SCHEMA,
    TranscriptionV6Response,
    evaluate_transcription_v6_response,
    resolved_problem_codes,
)

_HEX64_A = "a" * 64
_HEX64_B = "b" * 64
_HEX64_C = "c" * 64


def _base_request(
    *,
    answer_state: str = "source_absent",
    solution_state: str = "source_absent",
    answer_text: str | None = "55",
    solution_text: str | None = r"$C_{11}^9 = 55$",
    source_edition: str = "annotated",
) -> dict:
    return {
        "candidate_id": "cand-1",
        "bundle_hash": _HEX64_A,
        "input_content_hash": _HEX64_B,
        "candidate": {
            "question_type": "subjective",
            "stem_text": "求 $C_{11}^9$ 的值。",
            "options_json": None,
            "answer_text": answer_text,
            "solution_text": solution_text,
            "notes_text": None,
            "formulas": None,
            "figures": None,
        },
        "bundle": {
            "question_key": "q1",
            "answer_state": answer_state,
            "solution_state": solution_state,
            "parts": [{"part_id": "p1", "role": "question"}],
            "figure_assets": [],
        },
        "images": [{"image_id": "part:p1", "sha256": _HEX64_C}],
        "source_context": {
            "pipeline_version": "mineru-region-v1",
            "source_edition": source_edition,
        },
        "model": {"provider_id": "prov-1", "model_name": "gemini-2.5-pro"},
    }


def _base_response_payload(
    *,
    source_completeness: str = "complete",
    transcription: str = "consistent",
    answer_source: str = "present",
    solution_source: str = "present",
    answer_check: str = "ok",
    solution_check: str = "ok",
    corrections: list | None = None,
    unresolved: list | None = None,
    issues: list | None = None,
    source_conflicts: list | None = None,
) -> dict:
    return {
        "schema_version": TRANSCRIPTION_V6_SCHEMA,
        "candidate_id": "cand-1",
        "bundle_hash": _HEX64_A,
        "input_content_hash": _HEX64_B,
        "inspected_image_ids": ["part:p1"],
        "content_checks": {
            "source_completeness": source_completeness,
            "transcription": transcription,
            "figure_correspondence": "not_applicable",
        },
        "source_content": {
            "answer": answer_source,
            "solution": solution_source,
            "notes": "absent",
        },
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": answer_check,
            "solution_text": solution_check,
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "not_applicable",
        },
        "corrections": corrections or [],
        "unresolved": unresolved or [],
        "source_conflicts": source_conflicts or [],
        "issues": issues or [],
        "solution_regeneration": None,
        "confirmed_formula_figure_ids": [],
    }


def test_source_absent_conflict_resolved_when_ai_verifies_present_and_ok():
    request = _base_request(answer_state="source_absent", solution_state="source_absent")
    payload = _base_response_payload(
        source_conflicts=[
            {
                "field": "bundle.answer_state",
                "declared": "source_absent",
                "observed": "present",
                "evidence": {"image_ids": ["part:p1"], "observation": "原图包含【答案】55"},
            },
            {
                "field": "bundle.solution_state",
                "declared": "source_absent",
                "observed": "present",
                "evidence": {"image_ids": ["part:p1"], "observation": "原图包含【解析】"},
            },
        ],
    )
    decision = evaluate_transcription_v6_response(
        TranscriptionV6Response.model_validate(payload),
        request,
        blockers=["answer_source_state_conflict", "solution_source_state_conflict"],
    )
    assert decision.status == "passed"
    assert decision.issues == []


def test_source_absent_conflict_resolved_when_ai_confirms_absent_and_clears_field():
    request = _base_request(
        answer_state="source_absent",
        solution_state="selected",
        answer_text="误拼入的答案",
        solution_text="原图解析",
    )
    payload = _base_response_payload(
        transcription="needs_correction",
        answer_source="absent",
        solution_source="present",
        answer_check="incorrect",
        solution_check="ok",
        corrections=[
            {
                "field": "answer_text",
                "value": "",
                "source": "original",
                "certainty": "confirmed",
                "reason": "原图无答案，清除误拼入内容",
                "evidence": {"image_ids": ["part:p1"], "observation": "原图仅有题干和解析"},
            }
        ],
    )
    decision = evaluate_transcription_v6_response(
        TranscriptionV6Response.model_validate(payload),
        request,
        blockers=["answer_source_state_conflict"],
    )
    assert decision.status == "passed"
    assert decision.corrections == {"answer_text": ""}
    assert decision.issues == []


@pytest.mark.parametrize("field", ["answer", "solution"])
def test_not_selected_explicit_exclusion_never_auto_resolved(field):
    request = _base_request(
        answer_state="not_selected" if field == "answer" else "selected",
        solution_state="not_selected" if field == "solution" else "selected",
    )
    payload = _base_response_payload()
    decision = evaluate_transcription_v6_response(
        TranscriptionV6Response.model_validate(payload),
        request,
        blockers=[f"{field}_source_state_conflict"],
    )
    from app.services.imports.ai_review_text import structural_problem

    assert decision.status == "needs_review"
    assert any(
        item["code"] == "ai_review_structural_gate" and item["message"] == structural_problem(f"{field}_source_state_conflict")
        for item in decision.issues
    )


def test_student_edition_never_auto_resolves_present_answer_or_solution():
    request = _base_request(
        answer_state="source_absent",
        solution_state="source_absent",
        source_edition="student",
    )
    payload = _base_response_payload()
    decision = evaluate_transcription_v6_response(
        TranscriptionV6Response.model_validate(payload),
        request,
        blockers=["answer_source_state_conflict", "solution_source_state_conflict"],
    )
    from app.services.imports.ai_review_text import structural_problem

    assert decision.status == "needs_review"
    messages = [item["message"] for item in decision.issues]
    assert structural_problem("answer_source_state_conflict") in messages
    assert structural_problem("solution_source_state_conflict") in messages


def test_incomplete_source_blocks_conflict_resolution():
    request = _base_request(answer_state="source_absent", solution_state="source_absent")
    result = deepcopy(_base_response_payload(source_completeness="incomplete"))
    resolved = resolved_problem_codes(
        result,
        request["candidate"],
        {},
        bundle=request["bundle"],
        images=request["images"],
        source_context=request["source_context"],
    )
    assert "answer_source_state_conflict" not in resolved
    assert "solution_source_state_conflict" not in resolved


def test_pending_field_issue_blocks_only_that_field_conflict_resolution():
    request = _base_request(answer_state="source_absent", solution_state="source_absent")
    result = deepcopy(_base_response_payload())
    result["issues"] = [
        {
            "code": "answer_unclear",
            "field": "answer_text",
            "certainty": "uncertain",
            "message": "答案看不清",
            "evidence": {"image_ids": ["part:p1"], "observation": "字迹模糊"},
            "affected_fields": ["answer_text"],
            "resolved_by": [],
        }
    ]
    resolved = resolved_problem_codes(
        result,
        request["candidate"],
        {},
        bundle=request["bundle"],
        images=request["images"],
        source_context=request["source_context"],
    )
    assert "answer_source_state_conflict" not in resolved
    assert "solution_source_state_conflict" in resolved
