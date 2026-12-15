"""PDF 审核质量审计口径、12 题基线夹具与历史协议零模型调用重放守卫（离线契约测试）。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

from app.models import CandidateStatus, ImportJobStatus
from app.services.imports.ai_review import (
    _configuration,
    _material_pointer,
    current_ai_review_passed,
)
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    RECOGNITION_STRATEGY,
    REVIEW_POLICY,
    REVIEW_PURPOSE,
)
from app.services.imports.ai_review_compact import COMPACT_SCHEMA
from app.services.imports.ai_review_transcription import TRANSCRIPTION_SCHEMA
from app.services.imports.ai_review_contract import (
    SCHEMA,
    ReviewFailure,
    evaluate_response,
    public_model,
    review_echo_token,
)
from app.services.imports.ai_review_materials import content_snapshot, source_context
from app.services.imports.ai_review_safeguards import validate_repair_corrections
from app.services.imports.ai_review_transcription_v4 import TRANSCRIPTION_V4_SCHEMA
from app.services.imports.ai_review_transcription_v5 import TRANSCRIPTION_V5_SCHEMA
from app.services.imports.ai_review_transcription_v6 import (
    SOLUTION_REGENERATION_KEY,
    TRANSCRIPTION_V6_SCHEMA,
    TranscriptionV6Response,
    evaluate_transcription_v6_response,
)
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.questions.automatic_review import system_approval_payload
from app.services.questions.source_review import candidate_content_hash, content_hash_of

_HEX64_A = "a" * 64
_HEX64_B = "b" * 64
_HEX64_C = "c" * 64
_REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_audit_module():
    path = _REPO_ROOT / "scripts" / "audit_pdf_review_quality.py"
    spec = importlib.util.spec_from_file_location("audit_pdf_review_quality", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_AUDIT = _load_audit_module()


def _frozen_binding() -> dict:
    return {
        "binding_id": str(uuid.uuid4()),
        "provider_id": str(uuid.uuid4()),
        "config_version": 1,
        "provider_version": 1,
        "process_policy_version": 1,
        "purpose": REVIEW_PURPOSE,
        "requested_purpose": REVIEW_PURPOSE,
        "supports_images": True,
        "shared_from": None,
        "model_name": "gemini-2.5-pro",
        "model_capabilities": {"supports_images": True, "thinking_levels": ["low", "medium", "high"]},
        "request_parameters": {
            "max_input_chars": 120000,
            "max_output_tokens": 8192,
            "max_attempts": 5,
            "retry_delay_seconds": 10,
            "timeout_seconds": 60,
            "response_format": "json_object",
            "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "api_path": "/v1/chat/completions",
            "temperature": 0.0,
            "top_p": 1.0,
            "thinking_level": "medium",
        },
    }


def _make_job(*, question_keys: list[str] | None = None, ai_enabled: bool = True) -> SimpleNamespace:
    job_id = uuid.uuid4()
    paper_id = uuid.uuid4()
    keys = question_keys or ["q1"]
    bundle_entries = {
        key: {
            "region_revision": 1,
            "bundle_hash": _HEX64_A,
            "question_key": key,
        }
        for key in keys
    }
    stage_inputs: dict = {
        "pipeline_version": "mineru-region-v1",
        "source_edition": "annotated",
        "review_mode": "automatic" if ai_enabled else "manual",
        "review_policy": REVIEW_POLICY if ai_enabled else "two-human-gates-v1",
        "recognition_mode": "vision_llm",
        "recognition_strategy": RECOGNITION_STRATEGY if ai_enabled else "single-vision-v1",
    }
    if ai_enabled:
        stage_inputs["ai_review"] = {
            "schema": AI_REVIEW_SCHEMA,
            "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "binding": _frozen_binding(),
        }
        stage_inputs["review_policy_snapshot"] = {
            "version": 1,
            "similar_candidate_threshold": 0.82,
            "auto_duplicate_threshold": 0.96,
        }
    return SimpleNamespace(
        id=job_id,
        paper_id=paper_id,
        status=ImportJobStatus.succeeded,
        cancel_requested=False,
        stage_inputs=stage_inputs,
        stage_outputs={
            "regions": {
                "revision": 1,
                "confirmed_revision": 1,
                "source_artifact_id": "art-src-1",
                "bundles": {
                    "active": True,
                    "confirmed_revision": 1,
                    "questions": bundle_entries,
                },
            },
            "preparing_pdf": {"page_count": 2},
            "mineru": {"version": "2.0"},
        },
        stage_states={},
    )


def _make_candidate(
    job: SimpleNamespace,
    *,
    question_key: str = "q1",
    status: CandidateStatus = CandidateStatus.approved,
    stem_text: str = "已知随机变量 $X$ 服从二项分布，求 $E(X)$。",
    answer_text: str | None = "2",
    solution_text: str | None = "由期望公式得 $E(X)=2$。",
    notes_text: str | None = None,
    version: int = 2,
    source_order: int = 1,
    reviewed_by: uuid.UUID | None = None,
    reviewed_at: datetime | None = None,
    problems: list[dict] | None = None,
) -> SimpleNamespace:
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=job.id,
        status=status,
        version=version,
        source_order=source_order,
        question_type="subjective",
        stem_text=stem_text,
        options_json=None,
        answer_text=answer_text,
        solution_text=solution_text,
        analysis_text=None,
        key_point_text=None,
        notes_text=notes_text,
        formulas=None,
        figures=None,
        hard_gate_failed=False,
        reviewed_by=reviewed_by,
        reviewed_at=reviewed_at,
        duplicate_of_question_id=None,
        duplicate_evidence=None,
        split_evidence={
            "question_key": question_key,
            "bundle_hash": _HEX64_A,
            "region_revision": 1,
            "bound_region_revision": 1,
            "problems": list(problems or []),
        },
    )
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    return candidate


def _v1_passed_response(candidate_id: str, bundle_hash: str, input_hash: str) -> dict:
    check = {"status": "passed", "evidence": "原图与候选一致", "image_ids": ["part:p1"]}
    return {
        "schema": SCHEMA,
        "candidate_id": candidate_id,
        "bundle_hash": bundle_hash,
        "input_content_hash": input_hash,
        "status": "passed",
        "checks": {
            "source_completeness": check,
            "question_completeness": check,
            "figure_correspondence": check,
            "transcription": check,
            "options_and_formulas": check,
            "answer_presence": check,
            "solution_presence": check,
            "solvable": check,
            "answer_correctness": check,
            "solution_consistency": check,
        },
        "source_answer": "present",
        "source_solution": "present",
        "inspected_image_ids": ["part:p1"],
        "generated_answer": None,
        "generated_solution": None,
        "issues": [],
    }


def _v4_passed_response(candidate_id: str, bundle_hash: str, input_hash: str) -> dict:
    return {
        "schema_version": TRANSCRIPTION_V4_SCHEMA,
        "candidate_id": candidate_id,
        "bundle_hash": bundle_hash,
        "input_content_hash": input_hash,
        "inspected_image_ids": ["part:p1"],
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
        },
        "source_content": {"answer": "present", "solution": "present", "notes": "absent"},
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "ok",
            "solution_text": "ok",
            "figures": "not_applicable",
            "notes_text": "not_applicable",
            "formulas": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
    }


def _v5_passed_response(candidate_id: str, bundle_hash: str, input_hash: str) -> dict:
    payload = _v4_passed_response(candidate_id, bundle_hash, input_hash)
    payload["schema_version"] = TRANSCRIPTION_V5_SCHEMA
    payload["unresolved"] = []
    return payload


def _v6_passed_response(
    candidate_id: str,
    bundle_hash: str,
    input_hash: str,
    *,
    with_deferred_solution: bool = False,
) -> dict:
    payload = _v5_passed_response(candidate_id, bundle_hash, input_hash)
    payload["schema_version"] = TRANSCRIPTION_V6_SCHEMA
    payload["solution_regeneration"] = None
    payload["confirmed_formula_figure_ids"] = []
    if with_deferred_solution:
        payload["field_checks"]["solution_text"] = "uncertain"
        payload["unresolved"] = [
            {
                "field": "solution_text",
                "code": "source_unreadable",
                "message": "原图解析末行污损无法辨认",
                "evidence": {"image_ids": ["part:p1"], "observation": "解析末行模糊"},
                "affected_fields": ["solution_text"],
            }
        ]
        payload["issues"] = [
            {
                "code": "solution_unreadable",
                "field": "solution_text",
                "certainty": "uncertain",
                "message": "解析末行模糊需延后重生成",
                "evidence": {"image_ids": ["part:p1"], "observation": "解析末行模糊"},
                "affected_fields": ["solution_text"],
                "resolved_by": [],
            }
        ]
        payload["solution_regeneration"] = {
            "field": "solution_text",
            "reason": "原图解析末行污损，留待后续 AI 重生成",
            "evidence": {"image_ids": ["part:p1"], "observation": "解析末行模糊"},
        }
    return payload


def _attach_valid_ai_record(
    candidate: SimpleNamespace,
    job: SimpleNamespace,
    *,
    response_schema: str | None,
    with_deferred_solution: bool = False,
    attempts: list[dict] | None = None,
    reviewed_at: datetime | None = None,
) -> dict:
    original = content_snapshot(candidate)
    input_hash = candidate_content_hash(**original)
    binding = job.stage_inputs["ai_review"]["binding"]
    model = public_model(binding)
    bundle = {
        "question_key": candidate.split_evidence["question_key"],
        "answer_state": "selected",
        "solution_state": "selected",
        "parts": [{"part_id": "p1", "role": "question"}],
        "figure_assets": [],
    }
    images = [{"image_id": "part:p1", "sha256": _HEX64_C}]
    ctx = source_context(job)
    cid = str(candidate.id)
    if response_schema is None:
        raw_response = _v1_passed_response(cid, _HEX64_A, input_hash)
    elif response_schema in (COMPACT_SCHEMA, TRANSCRIPTION_SCHEMA, TRANSCRIPTION_V4_SCHEMA):
        raw_response = _v4_passed_response(cid, _HEX64_A, input_hash)
        raw_response["schema_version"] = response_schema
        if response_schema != TRANSCRIPTION_V4_SCHEMA:
            raw_response["source_content"].pop("notes")
            for field in ("notes_text", "formulas"):
                raw_response["field_checks"].pop(field)
        if response_schema == COMPACT_SCHEMA:
            raw_response["content_checks"].update(answer_correctness="correct", solution_consistency="consistent")
            raw_response["generated_content"] = {"answer_text": None, "solution_text": None}
    elif response_schema == TRANSCRIPTION_V5_SCHEMA:
        raw_response = _v5_passed_response(cid, _HEX64_A, input_hash)
    elif response_schema == TRANSCRIPTION_V6_SCHEMA:
        raw_response = _v6_passed_response(
            cid, _HEX64_A, input_hash, with_deferred_solution=with_deferred_solution,
        )
    elif response_schema == TRANSCRIPTION_V7_SCHEMA:
        job.stage_inputs["ai_review"]["response_schema"] = response_schema
        raw_response = {
            "schema_version": response_schema, "inspected_image_ids": ["part:p1"], "material": "complete",
            "echo_token": review_echo_token(dict(candidate_id=cid, bundle_hash=_HEX64_A, input_content_hash=input_hash)),
            "fields": {k: "match" if original.get(k) else "absent" for k in (
                "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures",
            )},
        }
    else:
        raise ValueError(f"unsupported schema: {response_schema}")

    request = {
        "candidate_id": cid,
        "bundle_hash": _HEX64_A,
        "input_content_hash": input_hash,
        "candidate": original,
        "bundle": bundle,
        "images": images,
        "source_context": ctx,
        "content_provenance": {},
        "model": model,
    }
    if response_schema is not None:
        request["response_schema"] = response_schema
    decision = evaluate_response(raw_response, request, blockers=[])
    assert decision.status == "passed"

    record: dict = {
        "schema": SCHEMA,
        "status": "passed",
        "issues": [],
        "checks": decision.checks,
        "bundle_hash": _HEX64_A,
        "input_content_hash": input_hash,
        "content_hash": content_hash_of(candidate),
        "model": model,
        "reviewed_at": (reviewed_at or datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)).isoformat(),
        "candidate_id": cid,
        "job_id": str(job.id),
        "candidate_version": 1,
        "result_version": 2,
        "config_fingerprint": _configuration(job.stage_inputs),
        "source_fingerprint": _material_pointer(candidate, job),
        "logical_call_id": str(uuid.uuid4()),
        "_original_content": original,
        "_validated_response": decision.response,
        "_attempts": list(attempts or [{"number": 1, "status": "received"}]),
        "_source_context": ctx,
        "_input_provenance": {},
        "_bundle": bundle,
        "_image_manifest": images,
    }
    if response_schema is not None:
        record["response_schema"] = response_schema
    if decision.result is not None:
        record["result"] = deepcopy(decision.result)
    candidate.split_evidence["ai_review"] = record
    if response_schema == TRANSCRIPTION_V6_SCHEMA and decision.result is not None:
        marker = decision.result.get(SOLUTION_REGENERATION_KEY)
        if marker is not None:
            candidate.split_evidence.setdefault("content_provenance", {})[SOLUTION_REGENERATION_KEY] = deepcopy(marker)
    return record


# ---------------------------------------------------------------------------
# 1. 审计口径测试（summarize_pdf_review_metrics）
# ---------------------------------------------------------------------------


def test_audit_metrics_separates_approvals_stale_history_legacy_none_and_retries():
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    reviewer_id = uuid.uuid4()
    job_ai = _make_job(question_keys=["q1", "q2", "q3", "q4", "q5", "q6", "q7"], ai_enabled=True)
    job_legacy = _make_job(question_keys=["legacy1"], ai_enabled=False)

    # c1: 系统自动批准 + 已发布（同时历史上有 2 次 ai_review_invalid_response 重试后通过）
    c1 = _make_candidate(job_ai, question_key="q1", status=CandidateStatus.processing, version=2, source_order=1)
    _attach_valid_ai_record(
        c1,
        job_ai,
        response_schema=TRANSCRIPTION_V6_SCHEMA,
        attempts=[
            {"number": 1, "status": "failed", "code": "ai_review_invalid_response"},
            {"number": 2, "status": "failed", "code": "ai_review_invalid_response"},
            {"number": 3, "status": "received"},
        ],
        reviewed_at=t0,
    )
    approval = system_approval_payload(c1, policy_version=1, job=job_ai)
    pub_id = str(uuid.uuid4())
    approval["published_question_id"] = pub_id
    c1.split_evidence["system_approval"] = approval
    c1.split_evidence["published_question_id"] = pub_id
    c1.status = CandidateStatus.approved
    c1.version = 3
    c1.reviewed_at = t0 + timedelta(minutes=1)

    # c2: AI 判 passed 后被人工编辑（stale + content_changed），审计差异可逆推编辑前哈希 -> 漏报
    c2 = _make_candidate(
        job_ai, question_key="q2", status=CandidateStatus.approved,
        stem_text="原题干（修改后）", version=3, source_order=2,
        reviewed_by=reviewer_id, reviewed_at=t0 + timedelta(minutes=5),
    )
    c2_old_hash = candidate_content_hash(
        question_type="subjective", stem_text="原题干（修改前）", options_json=None,
        answer_text="2", solution_text="由期望公式得 $E(X)=2$。", notes_text=None, formulas=None, figures=None,
    )
    c2.split_evidence["human_content_edited"] = True
    c2.split_evidence["human_approval"] = {
        "decision": "approve",
        "actor_user_id": str(reviewer_id),
        "content_hash": content_hash_of(c2),
        "bundle_hash": _HEX64_A,
    }
    c2.split_evidence["ai_review"] = {
        "schema": SCHEMA,
        "status": "stale",
        "stale_reason": "content_changed",
        "content_hash": c2_old_hash,
        "checks": {"transcription": {"status": "passed"}},
        "issues": [],
        "_validated_response": {"schema_version": TRANSCRIPTION_V6_SCHEMA},
        "_attempts": [{"number": 1, "status": "received"}],
        "reviewed_at": t0.isoformat(),
    }
    c2_edit_event = SimpleNamespace(
        action="review.edited",
        actor_user_id=reviewer_id,
        actor_role="reviewer",
        created_at=t0 + timedelta(minutes=3),
        changes={"stem_text": {"old": "原题干（修改前）", "new": "原题干（修改后）"}},
        evidence={},
    )

    # c3: AI 判 needs_review 后被人工修改并批准（stale + content_changed）-> 有效拦截
    c3 = _make_candidate(
        job_ai, question_key="q3", status=CandidateStatus.approved,
        answer_text="4", version=3, source_order=3,
        reviewed_by=reviewer_id, reviewed_at=t0 + timedelta(minutes=6),
    )
    c3_old_hash = candidate_content_hash(
        question_type="subjective", stem_text="已知随机变量 $X$ 服从二项分布，求 $E(X)$。", options_json=None,
        answer_text="3", solution_text="由期望公式得 $E(X)=2$。", notes_text=None, formulas=None, figures=None,
    )
    c3.split_evidence["human_content_edited"] = True
    c3.split_evidence["human_approval"] = {
        "decision": "approve",
        "actor_user_id": str(reviewer_id),
        "content_hash": content_hash_of(c3),
        "bundle_hash": _HEX64_A,
    }
    c3.split_evidence["ai_review"] = {
        "schema": SCHEMA,
        "status": "stale",
        "stale_reason": "content_changed",
        "content_hash": c3_old_hash,
        "checks": {"answer_presence": {"status": "failed"}},
        "issues": [{"code": "answer_mismatch", "message": "答案不一致"}],
        "_validated_response": {"schema_version": TRANSCRIPTION_V6_SCHEMA},
        "_attempts": [{"number": 1, "status": "received"}],
        "reviewed_at": t0.isoformat(),
    }
    c3_edit_event = SimpleNamespace(
        action="review.edited",
        actor_user_id=reviewer_id,
        actor_role="reviewer",
        created_at=t0 + timedelta(minutes=4),
        changes={"answer_text": {"old": "3", "new": "4"}},
        evidence={},
    )

    # c4: AI 判 needs_review 后人工未改动直接批准 -> 误报
    c4 = _make_candidate(
        job_ai, question_key="q4", status=CandidateStatus.approved,
        version=2, source_order=4, reviewed_by=reviewer_id, reviewed_at=t0 + timedelta(minutes=2),
    )
    c4.split_evidence["human_approval"] = {
        "decision": "approve",
        "actor_user_id": str(reviewer_id),
        "content_hash": content_hash_of(c4),
        "bundle_hash": _HEX64_A,
    }
    c4.split_evidence["ai_review"] = {
        "schema": SCHEMA,
        "status": "needs_review",
        "content_hash": content_hash_of(c4),
        "checks": {"transcription": {"status": "failed"}},
        "issues": [{"code": "ai_review_structural_gate", "message": "结构门禁"}],
        "_attempts": [{"number": 1, "status": "received"}],
        "reviewed_at": t0.isoformat(),
    }

    # c5: 历史无 AI 审核的 approved / none 候选 -> 人工批准，且不计入 unknown_history
    c5 = _make_candidate(
        job_legacy, question_key="legacy1", status=CandidateStatus.approved,
        version=2, source_order=5, reviewed_by=reviewer_id, reviewed_at=t0 + timedelta(minutes=1),
    )
    c5_approve_event = SimpleNamespace(
        action="review.approved",
        actor_user_id=reviewer_id,
        actor_role="reviewer",
        created_at=t0 + timedelta(minutes=1),
        changes={},
        evidence={"content_hash": content_hash_of(c5)},
    )

    # c6: 有 AI 审核记录但系统凭证被篡改 -> approved_origin_unknown + system_approval_replay_failed
    c6 = _make_candidate(job_ai, question_key="q6", status=CandidateStatus.approved, version=3, source_order=6)
    c6.split_evidence["system_approval"] = {"actor_role": "system", "decision": "approve", "content_hash": "tampered"}
    c6.split_evidence["ai_review"] = {
        "schema": SCHEMA,
        "status": "passed",
        "content_hash": content_hash_of(c6),
        "_attempts": [{"number": 1, "status": "received"}],
        "reviewed_at": t0.isoformat(),
    }

    # c7: 当前待审（review_required / failed），末次错误 ai_review_invalid_response（3 次尝试）
    c7 = _make_candidate(
        job_ai, question_key="q7", status=CandidateStatus.review_required,
        version=2, source_order=7, problems=[{"code": "block_role_unresolved"}],
    )
    c7.split_evidence["ai_review"] = {
        "schema": SCHEMA,
        "status": "failed",
        "content_hash": content_hash_of(c7),
        "issues": [{"code": "ai_review_invalid_response", "message": "格式无效"}],
        "_attempts": [
            {"number": 1, "status": "failed", "code": "ai_review_invalid_response"},
            {"number": 2, "status": "failed", "code": "ai_review_invalid_response"},
            {"number": 3, "status": "failed", "code": "ai_review_invalid_response"},
        ],
        "reviewed_at": t0.isoformat(),
    }

    report = _AUDIT.summarize_pdf_review_metrics(
        [c1, c2, c3, c4, c5, c6, c7],
        {job_ai.id: job_ai, job_legacy.id: job_legacy},
        {c2.id: [c2_edit_event], c3.id: [c3_edit_event], c5.id: [c5_approve_event]},
        {c1.id, c5.id},
    )

    totals = report["totals"]
    assert totals["active_candidates"] == 7
    assert totals["ai_reviewed"] == 6
    assert totals["ai_passed"] == 2  # c1, c6
    assert totals["system_approved"] == 1  # c1
    assert totals["human_approved"] == 4  # c2, c3, c4, c5
    assert totals["approved_origin_unknown"] == 1  # c6
    assert totals["system_approval_replay_failed"] == 1  # c6
    assert totals["published_candidates"] == 2  # c1, c5

    signals = report["quality_signals"]
    assert signals["false_negative_passed_human_edited"] == 1  # c2
    assert signals["needs_review_approved_edited"] == 1  # c3
    assert signals["false_alarm_needs_review_approved_unedited"] == 1  # c4
    assert signals["unknown_history"] == 0  # legacy approved / none (c5) 不再误计入

    pending = report["pending_review"]
    assert pending["total"] == 1  # 仅 c7，不含已批准的 c1
    assert pending["ai_status_counts"] == {"failed": 1}
    assert pending["last_error_codes"] == {"ai_review_invalid_response": 1}
    assert pending["structural_problems"] == {"block_role_unresolved": 1}

    invalid_retry = report["retries"]["error_codes"]["ai_review_invalid_response"]
    assert invalid_retry == {
        "attempts": 5,  # c1(2) + c7(3)
        "candidates": 2,  # c1, c7
        "currently_pending_candidates": 1,  # 仅 c7
    }


def test_audit_metrics_marks_untraceable_ai_edited_candidate_as_unknown_history():
    t0 = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc)
    reviewer_id = uuid.uuid4()
    job_ai = _make_job(question_keys=["q1"], ai_enabled=True)
    c = _make_candidate(
        job_ai, question_key="q1", status=CandidateStatus.approved,
        version=3, source_order=1, reviewed_by=reviewer_id, reviewed_at=t0 + timedelta(minutes=2),
    )
    c.split_evidence["human_content_edited"] = True
    c.split_evidence["human_approval"] = {
        "decision": "approve",
        "actor_user_id": str(reviewer_id),
        "content_hash": content_hash_of(c),
        "bundle_hash": _HEX64_A,
    }
    # AI 记录仍是 passed 但 content_hash 与当前不同，且缺少可逆推的 review.edited 审计事件
    c.split_evidence["ai_review"] = {
        "schema": SCHEMA,
        "status": "passed",
        "content_hash": "0" * 64,
        "_attempts": [{"number": 1, "status": "received"}],
        "reviewed_at": t0.isoformat(),
    }

    report = _AUDIT.summarize_pdf_review_metrics([c], {job_ai.id: job_ai}, {}, set())
    assert report["quality_signals"]["unknown_history"] == 1


# ---------------------------------------------------------------------------
# 2. 真实 12 题基线夹具：Q23（已写入 notes_text）与 Q24（防误放行反例）
# ---------------------------------------------------------------------------


def _q23_q24_request(*, notes_text: str | None, unassigned_blocks: list[str]) -> dict:
    candidate = {
        "question_type": "subjective",
        "stem_text": "已知事件 $A,B$ 满足 $P(A)=0.5, P(AB)=0.2$，求 $P(B\\mid A)$。",
        "options_json": None,
        "answer_text": "$0.4$",
        "solution_text": "$P(B\\mid A)=\\frac{P(AB)}{P(A)}=0.4$。",
        "notes_text": notes_text,
        "formulas": None,
        "figures": None,
    }
    return {
        "candidate_id": "cand-baseline",
        "bundle_hash": _HEX64_A,
        "input_content_hash": candidate_content_hash(**candidate),
        "candidate": candidate,
        "bundle": {
            "question_key": "q24",
            "answer_state": "selected",
            "solution_state": "selected",
            "parts": [{"part_id": "p1", "role": "question"}],
            "figure_assets": [],
            "unassigned_blocks": unassigned_blocks,
        },
        "images": [{"image_id": "part:p1", "sha256": _HEX64_C}],
        "source_context": {"pipeline_version": "mineru-region-v1", "source_edition": "annotated"},
        "model": {"provider_id": "prov-1", "model_name": "gemini-2.5-pro"},
    }


def test_q23_fixture_two_unassigned_notes_already_in_notes_text_still_blocked_by_current_gate():
    unassigned = ["【标注】【知识点】独立事件的概率", "【标注】【难度】中档"]
    request = _q23_q24_request(notes_text="\n".join(unassigned), unassigned_blocks=unassigned)
    payload = _v6_passed_response("cand-baseline", _HEX64_A, request["input_content_hash"])
    payload["source_content"]["notes"] = "present"
    payload["field_checks"]["notes_text"] = "ok"

    decision = evaluate_transcription_v6_response(
        TranscriptionV6Response.model_validate(payload),
        request,
        blockers=["block_role_unresolved"],
    )
    from app.services.imports.ai_review_text import structural_problem

    assert decision.status == "needs_review"
    assert any(
        item["code"] == "ai_review_structural_gate" and item["message"] == structural_problem("block_role_unresolved")
        for item in decision.issues
    )


def test_q24_negative_fixture_missing_unassigned_knowledge_tag_must_not_false_pass():
    """反误放行负例：未归属块【标注】【知识点】条件概率在最终所有字段均缺失，即使 AI 全通过也必须拦截。"""
    unassigned = ["【标注】【知识点】条件概率"]
    request = _q23_q24_request(notes_text=None, unassigned_blocks=unassigned)
    payload = _v6_passed_response("cand-baseline", _HEX64_A, request["input_content_hash"])
    # 模拟模型漏报：source_content.notes 误填 absent，所有检查均 ok/complete/consistent 且 issues=[]
    assert payload["content_checks"]["source_completeness"] == "complete"
    assert payload["content_checks"]["transcription"] == "consistent"
    assert payload["issues"] == []

    decision = evaluate_transcription_v6_response(
        TranscriptionV6Response.model_validate(payload),
        request,
        blockers=["block_role_unresolved"],
    )
    from app.services.imports.ai_review_text import structural_problem

    assert decision.status == "needs_review"
    assert any(
        item["code"] == "ai_review_structural_gate" and item["message"] == structural_problem("block_role_unresolved")
        for item in decision.issues
    )


# ---------------------------------------------------------------------------
# 3. 四类 ai_review_invalid_response 失败模式离线复现
# ---------------------------------------------------------------------------


def test_invalid_response_mode_1_malformed_json():
    request = _q23_q24_request(notes_text=None, unassigned_blocks=[])
    request["response_schema"] = TRANSCRIPTION_V6_SCHEMA
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response('{"schema_version": "question-ai-review-transcription-v6", "truncated": ', request, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"


@pytest.mark.parametrize(
    "bad_text",
    [
        "由公式得 \x0crac{1}{2}",  # \frac 未双写反斜杠导致 \f 控制字符
        "角度为 $\theta = 30^\\circ$".replace(r"\t", "\t"),  # 数学片段内 \theta 误转义为 Tab
    ],
)
def test_invalid_response_mode_2_unescaped_latex_control_chars(bad_text: str):
    with pytest.raises(ReviewFailure) as exc:
        validate_repair_corrections({"solution_text": bad_text})
    assert exc.value.code == "ai_review_invalid_response"


def test_invalid_response_mode_3_cross_field_enum_contradiction():
    request = _q23_q24_request(notes_text=None, unassigned_blocks=[])
    request["candidate"]["answer_text"] = None
    request["input_content_hash"] = candidate_content_hash(**request["candidate"])
    request["response_schema"] = TRANSCRIPTION_V6_SCHEMA

    payload = _v6_passed_response("cand-baseline", _HEX64_A, request["input_content_hash"])
    # 矛盾：source_content.answer="present" 但候选 answer_text 为空，却把 field_checks.answer_text 标为 ok
    payload["source_content"]["answer"] = "present"
    payload["field_checks"]["answer_text"] = "ok"

    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(payload, request, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"


def test_invalid_response_mode_4_extra_or_missing_schema_keys():
    request = _q23_q24_request(notes_text=None, unassigned_blocks=[])
    request["response_schema"] = TRANSCRIPTION_V6_SCHEMA

    extra_payload = _v6_passed_response("cand-baseline", _HEX64_A, request["input_content_hash"])
    extra_payload["status"] = "passed"  # v6 禁止额外键 status
    with pytest.raises(ReviewFailure) as exc_extra:
        evaluate_response(extra_payload, request, blockers=[])
    assert exc_extra.value.code == "ai_review_invalid_response"

    missing_payload = _v6_passed_response("cand-baseline", _HEX64_A, request["input_content_hash"])
    missing_payload.pop("field_checks")
    with pytest.raises(ReviewFailure) as exc_missing:
        evaluate_response(missing_payload, request, blockers=[])
    assert exc_missing.value.code == "ai_review_invalid_response"


# ---------------------------------------------------------------------------
# 4. 历史与当前协议（v1–v7，含 v6 延后标记）零模型调用重放守卫
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("response_schema", "with_deferred"),
    [
        (None, False),
        (COMPACT_SCHEMA, False),
        (TRANSCRIPTION_SCHEMA, False),
        (TRANSCRIPTION_V4_SCHEMA, False),
        (TRANSCRIPTION_V5_SCHEMA, False),
        (TRANSCRIPTION_V6_SCHEMA, False),
        (TRANSCRIPTION_V6_SCHEMA, True),
        (TRANSCRIPTION_V7_SCHEMA, False),
    ],
)
def test_historical_schema_zero_model_call_replay_and_tamper_rejection(
    response_schema: str | None,
    with_deferred: bool,
):
    job = _make_job(question_keys=["q1"], ai_enabled=True)
    candidate = _make_candidate(job, question_key="q1", status=CandidateStatus.approved, version=2)
    _attach_valid_ai_record(
        candidate,
        job,
        response_schema=response_schema,
        with_deferred_solution=with_deferred,
    )

    # 1) 合法历史记录可直接零模型调用重放通过
    assert current_ai_review_passed(candidate, job) is True

    # 2) 篡改候选正文内容 -> 重放必须失败
    tampered_content = deepcopy(candidate)
    tampered_content.stem_text = "篡改后的题干"
    assert current_ai_review_passed(tampered_content, job) is False

    # 3) 篡改 _image_manifest -> 重放必须失败
    tampered_manifest = deepcopy(candidate)
    if with_deferred:
        # 篡改图片摘要使延后标记与 _image_manifest 失配
        tampered_manifest.split_evidence["ai_review"]["_image_manifest"][0]["sha256"] = "0" * 64
    else:
        # 篡改 image_id 使 inspected_image_ids 覆盖校验失败
        tampered_manifest.split_evidence["ai_review"]["_image_manifest"][0]["image_id"] = "part:tampered"
    assert current_ai_review_passed(tampered_manifest, job) is False

    # 4) v6 延后标记被删除或篡改 -> 重放必须失败
    if with_deferred:
        removed_marker = deepcopy(candidate)
        removed_marker.split_evidence["content_provenance"].pop(SOLUTION_REGENERATION_KEY)
        assert current_ai_review_passed(removed_marker, job) is False

        tampered_marker = deepcopy(candidate)
        tampered_marker.split_evidence["content_provenance"][SOLUTION_REGENERATION_KEY]["reason"] = "被篡改原因"
        assert current_ai_review_passed(tampered_marker, job) is False
