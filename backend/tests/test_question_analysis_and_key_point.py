"""覆盖题目「分析」「点睛」字段的抽取、哈希兼容、AI 审核拆分、契约校验与公开展示。"""
from __future__ import annotations

from types import SimpleNamespace
import uuid

from app.schemas.candidates import CandidatePatch
from app.schemas.question import QuestionPatch
from app.services.imports.ai_review_contract import review_echo_token
from app.services.imports.ai_review_display import public_review_display
from app.services.imports.ai_review_materials import content_snapshot
from app.services.imports.ai_review_native_schema import transcription_v7_native_schema
from app.services.imports.ai_review_config import ZJW_RESOLUTION_POLICY
from app.services.imports.ai_review_safeguards import ReferenceVerifyResponse, verification_expectations
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from app.services.imports.ai_review_transcription_v7 import (
    TRANSCRIPTION_V7_SCHEMA,
    TranscriptionV7Response,
    evaluate_transcription_v7_response,
    validate_zjw_observation_scope,
    zjw_observation_limits,
)
from app.services.imports.stages import extract
from app.services.questions.source_review import candidate_content_hash, content_hash_of
from app.services.zjw import question_llm as zjw


def _zjw_bundle(*, answer_state="selected", solution_state="selected"):
    return {
        "question_key": "q0001",
        "question_no": "1",
        "bundle_hash": "ab" * 32,
        "region_revision": None,
        "answer_state": answer_state,
        "solution_state": solution_state,
        "parts": [
            {"part_id": "stem", "role": "question", "page_no": 1, "image_sha256": "11" * 32},
            {"part_id": "answer", "role": "answer", "page_no": 1, "image_sha256": "22" * 32},
        ],
        "figure_assets": [],
    }


def test_patch_schemas_accept_analysis_and_key_point():
    q_patch = QuestionPatch(version=2, analysis_text="先建系。", key_point_text="注意向量的正交性。")
    c_patch = CandidatePatch(version=3, analysis_text=None, key_point_text="点睛总结")
    assert q_patch.analysis_text == "先建系。"
    assert q_patch.key_point_text == "注意向量的正交性。"
    assert c_patch.analysis_text is None
    assert c_patch.key_point_text == "点睛总结"


def test_content_hash_and_snapshot_preserve_legacy_when_optional_fields_empty():
    base = candidate_content_hash(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        solution_text="详解如下。",
        formulas=None,
        figures=None,
    )
    with_none = candidate_content_hash(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        solution_text="详解如下。",
        analysis_text=None,
        key_point_text="",
        notes_text=None,
        formulas=None,
        figures=None,
    )
    with_analysis = candidate_content_hash(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        solution_text="详解如下。",
        analysis_text="先化简再求解。",
        formulas=None,
        figures=None,
    )
    with_key_point = candidate_content_hash(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        solution_text="详解如下。",
        analysis_text="先化简再求解。",
        key_point_text="关键转化。",
        formulas=None,
        figures=None,
    )
    assert base == with_none
    assert with_analysis != base
    assert with_key_point != with_analysis

    empty_candidate = SimpleNamespace(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        analysis_text=None,
        solution_text="详解如下。",
        key_point_text=None,
        notes_text=None,
        formulas=None,
        figures=None,
    )
    snap_empty = content_snapshot(empty_candidate)
    assert "analysis_text" not in snap_empty
    assert "key_point_text" not in snap_empty
    assert "notes_text" not in snap_empty

    rich_candidate = SimpleNamespace(**{**empty_candidate.__dict__, "analysis_text": "分析", "key_point_text": "点睛"})
    snap_rich = content_snapshot(rich_candidate)
    assert snap_rich["analysis_text"] == "分析"
    assert snap_rich["key_point_text"] == "点睛"


def test_zjw_extract_persists_analysis_key_point_and_clears_when_solution_absent():
    bundle = _zjw_bundle()
    prompt = zjw._vision_prompt(bundle, include_notes=False)
    assert '"analysis":""' in prompt
    assert '"key_point":""' in prompt
    assert "notes_text" not in prompt

    raw = {
        "question_key": "q0001",
        "question_no": "1",
        "stem_markdown": "求最大值。",
        "options": [],
        "answer": "$\\frac{\\sqrt{21}}{7}$",
        "analysis": "建立空间直角坐标系进行求解。",
        "solution": "以 $O$ 为坐标原点建系。",
        "key_point": "空间向量数量积的最值问题可直接建系解决。",
        "formulas": [],
        "figure_refs": [],
        "asset_decisions": [],
        "source_refs": {
            "stem_markdown": ["stem"],
            "options": [],
            "answer": ["answer"],
            "solution": ["answer"],
            "formulas": [],
        },
        "problems": [],
    }
    parsed = zjw._recognize_prepared(bundle, lambda _c: raw, source_order=1, edition="annotated")
    assert parsed["analysis"] == "建立空间直角坐标系进行求解。"
    assert parsed["key_point"] == "空间向量数量积的最值问题可直接建系解决。"

    added = []
    db = SimpleNamespace(add=added.append, flush=lambda: None)
    job = SimpleNamespace(id=uuid.uuid4(), stage_inputs={"source_edition": "annotated"})
    zjw._insert_candidate(db, job, {**parsed, "input_fingerprint": "fp"})
    candidate = added[0]
    assert candidate.analysis_text == "建立空间直角坐标系进行求解。"
    assert candidate.key_point_text == "空间向量数量积的最值问题可直接建系解决。"
    assert candidate.split_evidence["content_hash"] == content_hash_of(candidate)
    provenance = candidate.split_evidence["content_provenance"]
    assert provenance["analysis"]["source"] == "original"
    assert provenance["key_point"]["source"] == "original"

    student_bundle = _zjw_bundle(answer_state="source_absent", solution_state="source_absent")
    student_raw = {
        **raw,
        "source_refs": {"stem_markdown": ["stem"], "options": [], "answer": [], "solution": [], "formulas": []},
    }
    student_res = extract.validate_visual_result(student_bundle, student_raw, source_order=1)
    assert student_res["answer"] == ""
    assert student_res["solution"] == ""
    assert student_res["analysis"] == ""
    assert student_res["key_point"] == ""


def test_ai_review_v7_native_schema_splits_analysis_and_key_point_with_display_projection():
    schema = transcription_v7_native_schema()
    obs_props = schema["$defs"]["Observations"]["properties"]
    assert {"analysis_text", "key_point_text"}.issubset(obs_props)
    assert "default" not in obs_props["analysis_text"]

    bundle = _zjw_bundle()
    candidate = SimpleNamespace(
        question_type="subjective",
        stem_text="求最大值。",
        options_json=None,
        answer_text="1",
        analysis_text=None,
        solution_text="建立坐标系。关键点在于建系。",
        key_point_text=None,
        notes_text=None,
        formulas=None,
        figures=None,
    )
    snapshot = content_snapshot(candidate)
    request = {
        "candidate_id": str(uuid.uuid4()),
        "bundle_hash": "b" * 64,
        "input_content_hash": "c" * 64,
        "question_key": "q0001",
        "bundle": {**bundle, SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []}},
        "candidate": snapshot,
        "model": {"model_name": "test-model"},
        "images": [
            {"image_id": "part:stem", "role": "stem", "sha256": "11" * 32},
            {"image_id": "part:answer", "role": "answer", "sha256": "22" * 32},
        ],
        "source_context": {"resolution_policy": ZJW_RESOLUTION_POLICY},
    }
    descriptor = {"candidate": {**snapshot, "figures": []}}
    limits = zjw_observation_limits(request, descriptor)
    assert len(limits["scalar_state"]) == 7
    request["_observation_limits"] = limits

    echo = review_echo_token(request)
    ev = {"image_ids": ["part:answer"], "observation": "答案原图含分析与点睛栏目"}
    wire = {
        "schema_version": TRANSCRIPTION_V7_SCHEMA,
        "echo_token": echo,
        "inspected_image_ids": ["part:stem", "part:answer"],
        "material": "complete",
        "fields": {
            "stem_text": "match",
            "options_json": "absent",
            "answer_text": "match",
            "analysis_text": {"issue_type": "content_assignment", "action": "add", "value": "先建系设点。", "evidence": ev},
            "solution_text": {"issue_type": "text_incorrect", "action": "replace", "value": "建立坐标系求解。", "evidence": ev},
            "key_point_text": {"issue_type": "content_assignment", "action": "add", "value": "关键点在于建系。", "evidence": ev},
            "notes_text": "absent",
            "figures": "absent",
            "formulas": "absent",
        },
        "solution_figure_required": False,
    }
    assert validate_zjw_observation_scope(wire, request) is True
    parsed_wire = TranscriptionV7Response.model_validate(wire)
    decision = evaluate_transcription_v7_response(parsed_wire, request, blockers=[])
    assert decision.corrections["analysis_text"] == "先建系设点。"
    assert decision.corrections["solution_text"] == "建立坐标系求解。"
    assert decision.corrections["key_point_text"] == "关键点在于建系。"

    expected = verification_expectations(
        request,
        {**snapshot, **decision.corrections},
        ["transcription_repair"],
        primary_fields=wire["fields"],
    )
    assert set(expected["checked_fields"]) == set(obs_props)
    verify = ReferenceVerifyResponse.model_validate({
        "schema_version": "question-ai-review-post-repair-verify-v1",
        "echo_token": expected["echo_token"],
        "inspected_image_ids": ["part:stem", "part:answer"],
        "verified": True,
        "issues": [],
        "checked_fields": expected["checked_fields"],
        "solution_figures": "none",
        "solution_figure_ids": [],
        "reference_equivalences": [],
    })
    assert len(verify.checked_fields) == 9

    display = public_review_display(
        {
            "_validated_response": wire,
            "result": {
                "applied_corrections": [
                    {"field": "analysis_text", "before": None, "after": "先建系设点。", "evidence": ev},
                    {"field": "key_point_text", "before": None, "after": "关键点在于建系。", "evidence": ev},
                ],
                "repair_outcomes": [],
                "corrections": [],
                "issues": [],
                "unresolved": [],
            },
        },
        {"status": "passed", "result": {"applied_corrections": [
            {"field": "analysis_text", "before": None, "after": "先建系设点。", "evidence": ev},
            {"field": "key_point_text", "before": None, "after": "关键点在于建系。", "evidence": ev},
        ], "repair_outcomes": [], "corrections": [], "issues": [], "unresolved": []}},
    )
    assert display["status"] == "corrected"
    assert [item["field"] for item in display["items"]] == ["analysis_text", "key_point_text"]
