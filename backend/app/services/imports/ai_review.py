"""主识别后的逐题 AI 审核；独立命名空间，不领取或推进 embedding 阶段。

``reviewer(request: dict) -> dict | str`` 是同步离线注入。请求只有候选快照、
核验材料摘要、送审图字节、消息及公开冻结标识，没有 Session、ORM 或凭证。
本入口拥有短事务边界；调用方须先提交主识别产物，再在向量化领取之前调用。
"""
from __future__ import annotations

import asyncio
from concurrent.futures import FIRST_COMPLETED, CancelledError, Future, ThreadPoolExecutor, wait
import contextvars
import json
import logging
import time
import os
import re
import uuid
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import dataclass, field as dataclass_field, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace

import httpx

from sqlalchemy import delete, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm.exc import StaleDataError

from app.clients.retry_policy import (
    MODEL_UPSTREAM_UNAVAILABLE, TRANSIENT_STREAM_ERROR_CODES, UPSTREAM_UNAVAILABLE_STATUSES,
    compute_backoff_seconds, extract_retry_after_seconds,
)
from app.models import (
    AuditEvent, CandidateStatus, ImportJob, ImportJobStage, ImportJobStatus, ModelBinding,
    ModelBindingStatus, PaperQuestion, QuestionCandidate, QuestionEmbedding,
)
from app.clients.split_constants import SECONDARY_REVIEW_PURPOSE
from app.services.imports.ai_review_config import (
    REVIEW_PURPOSE, SECONDARY_REVIEW_POLICY_ADJUDICATE, SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF,
    ZJW_RESOLUTION_POLICY, ZJW_REVIEW_POLICY, ai_review_enabled, pdf_consistency,
)
from app.services.imports.ai_review_adjudication import (
    build_adjudication_replay_request, build_adjudication_request,
    evaluate_and_compose_adjudication, is_adjudicate_policy, is_secondary_off,
)
from app.services.imports.ai_review_contract import (
    JSON_ESCAPE_DIAGNOSTIC, SCHEMA, Decision, ReviewFailure, ReviewReason, canonical_hash, evaluate_response,
    failure_decision, private_raw_result, public_model, review_echo_token,
)
from app.services.imports.ai_review_materials import (
    content_snapshot, image_manifest, prepare_request, recheck_materials, source_context,
)
from app.services.imports.ai_review_reprints import (
    exclusion_pairs, only_figure_relations_changed, requires_reprint_check, review_hints, supports_exclusions,
)
from app.services.questions.figure_duplicates import (
    RELATION_FIELDS, has_relations, match_confirmed_sources, validate_duplicate_relations,
)
from app.services.questions.review_consistency import automatic_content_issues
from app.services.questions.pdf_presentation import PDF_LINKS, resolve_presentation
from app.services.imports.pdf_review_receipts import can_retry_primary, matches_secondary_receipt, secondary_receipt
from app.services.imports.ai_review_resolution import (
    check_reference_source, missing_page_evidence, reference_policy, resolve_reference_review, verification_reasons,
)
from app.services.imports.ai_review_safeguards import (
    POST_REPAIR_VERIFY_SCHEMA, build_verification_request, confirmed_exclusion_pairs, escalated_thinking_level,
    evaluate_verification_response, dynamic_thinking_levels, initial_thinking_level, sanitize_jsonb_payload,
    validate_repair_corrections, verification_expectations,
)
from app.services.imports.ai_review_text import review_checks_match, verification_failure_code
from app.services.imports.ai_review_transcription import TRANSCRIPTION_SCHEMA
from app.services.imports.ai_review_transcription_v4 import (
    TRANSCRIPTION_V4_SCHEMA, correction_provenance, resolved_problem_codes,
)
from app.services.imports.ai_review_transcription_v5 import (
    TRANSCRIPTION_V5_SCHEMA, resolved_problem_codes as v5_resolved_problem_codes,
)
from app.services.imports.ai_review_transcription_v6 import (
    SOLUTION_REGENERATION_KEY, TRANSCRIPTION_V6_SCHEMA,
    resolved_problem_codes as v6_resolved_problem_codes,
)
from app.services.imports.ai_review_native_schema import transcription_v7_native_schema
from app.services.imports.ai_review_transcription_v7 import (
    TRANSCRIPTION_V7_SCHEMA, ZJW_TEXT_ACTIONS, resolved_problem_codes as v7_resolved_problem_codes,
)
from app.services.imports.llm_question_split import SplitModelError
from app.services.imports.recognition import (
    PIPELINE_ZJW_QUESTION, import_secondary_review_enabled_sync, load_frozen_model, resolve_binding_sync,
)
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.services.imports.worker_leases import (
    attempt_owner, dead_ai_review_executors, dead_instances,
    register_ai_review_executor, release_ai_review_attempt,
)
from app.services.questions.content_provenance import candidate_content_provenance, field_content_hash
from app.services.questions.source_review import (
    approval_blockers, candidate_content_hash, content_hash_of, is_active_candidate,
    is_zjw_manual_candidate, manual_content_missing,
)
from app.services.settings.ai_concurrency import get_ai_concurrency
from app.services.settings.model_providers import get_model_http_gateway
from app.services.settings.provider_protocol import NATIVE_SCHEMA_API_STYLES, StrictJsonSchema
from app.services.settings.usage_accounting import ModelCallContext
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD, SOLUTION_FIGURE_REVIEW_REASON
from app.utils.errors import BusinessError

logger = logging.getLogger(__name__)
_NAMESPACE = "ai_review"
_DIGEST = re.compile(r"^[0-9a-f]{64}$")
_TERMINAL = {"passed", "needs_review", "failed"}
_RECOVERY_NAMESPACE = "ai_review_recovery"
_RETRYABLE_FAILURES = {"ai_review_timeout", "ai_review_call_failed", "ai_review_invalid_response"}
_RECOVERABLE_FAILURES = {*_RETRYABLE_FAILURES, "ai_review_budget_exhausted"}
_CONFIRMATION_REQUIRED_REVIEW_CODES = frozenset({
    "ai_review_receipt_unknown",
    "ai_review_source_invalid",
    "ai_review_config_invalid",
})
# “expected_missing” 只表示所选材料预期包含该字段，不证明原图实际有内容。
# 仅在对应候选字段仍为空时交审核裁决；真图存在而漏识、材料不全仍由严格合同阻断。
_EMPTY_PROBLEMS = {
    "missing_answer": "answer_text",
    "missing_solution": "solution_text",
    "answer_expected_missing": "answer_text",
    "solution_expected_missing": "solution_text",
}


@dataclass(frozen=True)
class _Run:
    job_id: uuid.UUID
    token: str
    owner: str | None
    executor: str
    config_fingerprint: str
    source_fingerprint: str
    binding: dict
    candidate_ids: tuple[uuid.UUID, ...]
    recovery_operation_id: str | None = None
    recovery_candidate_ids: tuple[uuid.UUID, ...] = ()
    recovery_parameters: dict | None = None
    review_only: bool = False
    secondary_review: dict | None = None
    secondary_review_skip_reason: str | None = None
    current_verify_ids: tuple[uuid.UUID, ...] = ()
    current_secondary: dict | None = None
    pdf_guarded: bool = False


@dataclass(frozen=True)
class _Claim:
    candidate_id: uuid.UUID
    version: int
    content_hash: str
    bundle_hash: str | None
    question_key: str | None
    source_fingerprint: str | None
    input_fingerprint: str
    original: dict
    blockers: tuple[str, ...]
    retry_feedback: str | None = None
    primary_attempt: dict | None = None
    primary_binding: dict | None = None


class _CandidateChanged(Exception):
    pass


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _digest(value: object) -> bool:
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _superseded() -> ImportStageSuperseded:
    return ImportStageSuperseded("AI_REVIEW_SUPERSEDED", "逐题审核执行权或来源已变化，本次执行停止", retryable=False)


def _configuration(inputs: dict) -> str:
    snapshot = {key: inputs.get(key) for key in (
        "ai_review", "recognition_strategy", "review_policy", "review_mode",
        "recognition_mode", "pipeline_version", "source_edition",
    )}
    if "zjw_review_policy" in inputs:
        snapshot["zjw_review_policy"] = inputs["zjw_review_policy"]
    return canonical_hash(snapshot)


def _job_source(job) -> str:
    inputs = _mapping(job.stage_inputs)
    outputs = _mapping(job.stage_outputs)
    if inputs.get("pipeline_version") == PIPELINE_ZJW_QUESTION:
        return canonical_hash({key: inputs.get(key) for key in ("pipeline_version", "source_url", "source_edition")})
    regions = _mapping(outputs.get("regions"))
    return canonical_hash({
        "regions": {key: regions.get(key) for key in ("revision", "confirmed_revision", "bundles", "source_artifact_id")},
        "pdf": outputs.get("preparing_pdf"),
        "mineru": outputs.get("mineru"),
    })


def _material_pointer(candidate, job) -> str | None:
    """无 IO 的当前指针校验；真实字节由执行时及发布前的材料读取器校验。"""
    evidence = _mapping(candidate.split_evidence)
    digest, key = evidence.get("bundle_hash"), evidence.get("question_key")
    if not _digest(digest) or not isinstance(key, str) or not key:
        return None
    outputs = _mapping(job.stage_outputs)
    if _mapping(job.stage_inputs).get("pipeline_version") == PIPELINE_ZJW_QUESTION:
        from app.services.zjw.question_llm import zjw_bundle_hash

        entry = _mapping(_mapping(_mapping(outputs.get("zjw_questions")).get("questions")).get(key))
        bundle = _mapping(entry.get("bundle"))
        try:
            parts = bundle["parts"]
            if (bundle.get("source_type") != "zjw_question" or bundle.get("question_key") != key
                    or bundle.get("bundle_hash") != digest or zjw_bundle_hash(bundle) != digest
                    or not parts or any(part.get("role") not in {"question", "shared", "answer", "solution", "answer_solution"}
                                        or part.get("page_no") is not None or part.get("rect") is not None for part in parts)
                    or _mapping(evidence.get("materials")).get("image_sha256") != [part["image_sha256"] for part in parts]):
                return None
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
        pointer = {"bundle": bundle, "source": _job_source(job)}
        if source_context(job).get("resolution_policy") == ZJW_RESOLUTION_POLICY:
            # 绑定提取时的原始定位摘要。人工改框不改变原始材料和题干公式的凭证。
            pointer["solution_detection_hash"] = _mapping(evidence.get("materials")).get("solution_detection_hash")
        return canonical_hash(pointer)
    regions = _mapping(outputs.get("regions"))
    bundles = _mapping(regions.get("bundles"))
    entry = _mapping(_mapping(bundles.get("questions")).get(key))
    revision = regions.get("confirmed_revision")
    if (bundles.get("active") is not True or type(revision) is not int
            or revision != regions.get("revision") or revision != bundles.get("confirmed_revision")
            or entry.get("region_revision") != revision or entry.get("bundle_hash") != digest
            or evidence.get("bound_region_revision", evidence.get("region_revision")) != revision):
        return None
    pointer = {"pointer": entry, "source": _job_source(job)}
    if hints := review_hints(evidence):
        pointer["reprint_review"] = hints
    return canonical_hash(pointer)


def _human_touched(candidate, *, include_decisions: bool = True) -> bool:
    evidence = _mapping(candidate.split_evidence)
    provenance = _mapping(evidence.get("content_provenance"))
    return bool(
        evidence.get("human_content_edited")
        or any(_mapping(ref).get("duplicate_origin") == "manual" for ref in getattr(candidate, "figures", None) or [])
        or evidence.get("generation_id") or evidence.get("regenerated_from_id")
        or (include_decisions and (
            evidence.get("human_approval") or getattr(candidate, "reviewed_by", None)
            or (getattr(candidate, "reviewed_at", None) and not evidence.get("system_approval"))
        ))
        or any(_mapping(item).get("source") == "human" for item in provenance.values())
        or _mapping(evidence.get("regeneration")).get("status") in {"queued", "running", "completed"}
    )


def _manual_content_message(candidate) -> str:
    """主识别未交付正文时说明原因；内容安全过滤换模型可解，其他情况保留来源待人工补录。"""
    from app.services.zjw.question_response import CONTENT_FILTERED_MESSAGE

    failure = _mapping(_mapping(candidate.split_evidence).get("recognition_failure"))
    if failure.get("code") == "ZJW_QUESTION_CONTENT_FILTERED":
        return f"本题主识别未交付正文：{CONTENT_FILTERED_MESSAGE}；未调用审核模型"
    return "本题主识别未交付正文，已保留来源待人工补录；未调用审核模型"


def _write_protected(candidate) -> bool:
    return bool(
        not is_active_candidate(candidate) or _human_touched(candidate)
        or candidate.status in {CandidateStatus.approved, CandidateStatus.duplicate, CandidateStatus.rejected}
        or _mapping(candidate.split_evidence).get("published_question_id")
    )


def _problem_code(value: object) -> str:
    value = value.get("code") if isinstance(value, dict) else value
    return value if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_:-]{0,100}", value) else "unknown_structural_issue"


def _blockers(candidate, job) -> list[str]:
    evidence = _mapping(candidate.split_evidence)
    problems = evidence.get("problems") or []
    if not isinstance(problems, list):
        return ["invalid_structural_problems"]
    codes = [_problem_code(value) for value in problems]
    remaining = [code for code in codes if code not in _EMPTY_PROBLEMS
                 or bool(str(getattr(candidate, _EMPTY_PROBLEMS[code], None) or "").strip())]
    remaining.extend(approval_blockers(candidate))
    # 旧冻结协议不换模型也不扩权，遇到新的重复图待核验线索必须转人工。
    if (_mapping(_mapping(job.stage_inputs).get(_NAMESPACE)).get("response_schema") != TRANSCRIPTION_V7_SCHEMA
            and (requires_reprint_check(review_hints(evidence)) or has_relations(getattr(candidate, "figures", None)))):
        remaining.append("reprint_unresolved")
    declared = _mapping(evidence.get("content_provenance"))
    valid = candidate_content_provenance(candidate)
    if any(_mapping(entry).get("source") == "ai_generated" and field not in valid for field, entry in declared.items()):
        remaining.append("ai_generated_provenance_invalid")
    if candidate.hard_gate_failed and not codes:
        remaining.append("unresolved_hard_gate")
    # 审核通过后 problems 可消除，按原始定位声明重放时仍需重新举证。
    if (source_context(job).get("resolution_policy") == ZJW_RESOLUTION_POLICY
            and _mapping(evidence.get(SOLUTION_FIGURE_FIELD)).get("status") == "uncertain"):
        remaining.append(SOLUTION_FIGURE_REVIEW_REASON)
    return sorted(set(remaining))


def verified_replay_inputs(job) -> dict:
    """仅为原模型复核构造解析版策略，整卷冻结输入与模型绑定保持原样。"""
    inputs = job.stage_inputs
    review = _mapping(inputs.get(_NAMESPACE))
    if not ai_review_enabled(inputs) or "resolution_policy" in review or not review.get("secondary_review"):
        raise ValueError("复核要求历史自动审核任务及独立二审绑定")
    scoped = {**inputs, _NAMESPACE: {**review, "resolution_policy": ZJW_RESOLUTION_POLICY}}
    # 新策略在这里统一校验组卷网解析版、MinerU 定位和转写协议。
    ai_review_enabled(scoped)
    return scoped


def _replay_job(candidate, job, record: dict, *, stem_only: bool = False):
    """逐题授权只选择重放协议，后续仍须核验完整原始回执和当前内容。"""
    state = _mapping(_mapping(getattr(job, "stage_states", None)).get(_NAMESPACE))
    entry = _mapping(_mapping(state.get("questions")).get(str(candidate.id)))
    if "verified_replay" not in entry:
        return job
    if stem_only and record.get("status") == "stale" and record.get("stale_reason") == "content_changed":
        # 专用改框流程只覆盖这三个状态字段。还原仅用于匹配原题干公式凭证。
        record = {**record, "status": "passed"}
        record.pop("stale_reason")
        record.pop("stale_at", None)
    if (record.get("status") != "passed" or "_recovery_operation_id" in record
            or _mapping(record.get("post_repair_verification")).get("verified") is not True
            or entry["verified_replay"] != {
                "policy": ZJW_RESOLUTION_POLICY,
                "base_config_fingerprint": _configuration(job.stage_inputs),
                "record_hash": canonical_hash(record),
                "candidate_id": str(candidate.id),
                "job_id": str(job.id),
            }):
        raise ValueError("逐题复核授权与审核记录不一致")
    return SimpleNamespace(
        id=job.id, stage_inputs=verified_replay_inputs(job),
        stage_states=job.stage_states, stage_outputs=job.stage_outputs,
    )


def _record_matches(candidate, job, record: dict) -> bool:
    evidence = _mapping(candidate.split_evidence)
    return bool(
        record.get("schema") == SCHEMA
        and record.get("candidate_id") == str(candidate.id)
        and record.get("job_id") == str(job.id)
        and getattr(candidate, "import_job_id", None) == job.id
        and record.get("config_fingerprint") == _configuration(job.stage_inputs)
        and record.get("content_hash") == evidence.get("content_hash") == content_hash_of(candidate)
        and record.get("bundle_hash") == evidence.get("bundle_hash")
        and record.get("source_fingerprint") == _material_pointer(candidate, job)
    )


def _record_binding(candidate, job, record: dict) -> dict:
    """仅接受与持久恢复操作及目标绑定的独立当前模型快照。"""
    operation = record.get("_primary_operation_id", record.get("_recovery_operation_id"))
    marker = _recovery_state(job)
    history = marker.get("_history") if isinstance(marker.get("_history"), list) else []
    for item in [marker, *history]:
        if (isinstance(item, dict) and (item.get("mode") in {"current_model_review_only", "current_model_verify"}
                                          or isinstance(item.get("binding"), dict))
                and str(candidate.id) not in item.get("verify_candidate_ids", [])
                and item.get("operation_id") == operation
                and str(candidate.id) in item.get("candidate_ids", [])
                and item.get("input_fingerprint") == canonical_hash(job.stage_inputs)):
            binding = item.get("binding")
            from app.services.imports.ai_review_config import _validate_binding
            _validate_binding(binding)
            if item.get("binding_fingerprint") == canonical_hash(binding):
                return binding
            raise ValueError("invalid recovery binding fingerprint")
    return job.stage_inputs[_NAMESPACE]["binding"]


_PUBLIC_MODEL_KEYS = frozenset({
    "purpose",
    "binding_id",
    "config_version",
    "model_name",
    "provider_id",
    "provider_version",
    "process_policy_version",
})


def _valid_live_public_model(model: object) -> bool:
    """运行中/排队任务热切换审核模型后，记录中的公开模型标识须结构完整且无多余/敏感键。"""
    if not isinstance(model, dict) or not set(model).issubset(_PUBLIC_MODEL_KEYS):
        return False
    if model.get("purpose") != REVIEW_PURPOSE:
        return False
    name = model.get("model_name")
    if not isinstance(name, str) or not name.strip():
        return False
    for id_key in ("binding_id", "provider_id"):
        raw_id = model.get(id_key)
        if not isinstance(raw_id, str):
            return False
        try:
            uuid.UUID(raw_id)
        except ValueError:
            return False
    version = model.get("config_version")
    if type(version) is not int or version < 1:
        return False
    for opt_ver in ("provider_version", "process_policy_version"):
        if opt_ver in model and (type(model[opt_ver]) is not int or model[opt_ver] < 1):
            return False
    return True


def _record_model_valid(candidate, job, record: dict) -> bool:
    """校验审核记录上的模型标识：历史指定恢复须精确匹配恢复快照，常规执行允许热切换后的合法公开模型。"""
    expected = public_model(_record_binding(candidate, job, record))
    actual = record.get("model")
    if actual == expected:
        return True
    if record.get("_primary_operation_id") or record.get("_recovery_operation_id"):
        return False
    return _valid_live_public_model(actual)


def _primary_receipt(attempts: list[dict]) -> dict:
    """完整初审之后只能有本轮二审。中间仅允许已登记退避的技术失败或增强二审单次格式纠错。"""
    index = len(attempts) - 1
    while index >= 0 and attempts[index].get("phase") == "verify":
        item = attempts[index]
        valid_retry = (
            (item.get("retry_action") == "backoff" and item.get("code") in _VERIFY_RETRY_CODES)
            or (item.get("retry_action") == "correct" and item.get("code") == "ai_review_invalid_response")
        )
        if index != len(attempts) - 1 and (item.get("status") != "failed" or not valid_retry):
            raise ValueError("invalid verification retry")
        index -= 1
    if (index < 0 or attempts[index].get("phase") or attempts[index].get("status") != "received"
            or any(a.get("phase") or a.get("status") != "failed" for a in attempts[:index])):
        raise ValueError("missing primary receipt")
    return attempts[index]


def _pair_set(pairs: list[dict] | None) -> set[tuple[str, str]]:
    return {(str(item["figure_id"]), str(item["kept_figure_id"])) for item in pairs or []}


def _validate_preserved_figures(request: dict, response: object, figures: object) -> bool:
    bundle = request["bundle"]
    validate_duplicate_relations(
        figures,
        options_json=request["candidate"].get("options_json"),
        figure_refs=bundle.get("figure_assets"),
        text_fields=[
            request["candidate"].get(key)
            for key in ("stem_text", "answer_text", "solution_text", "notes_text", "formulas")
        ],
    )
    if pdf_consistency(request):
        conflicts = automatic_content_issues(
            {**request["candidate"], "figures": figures},
            figure_refs=bundle.get("figure_assets") or [],
            auxiliary_required=bool(_mapping(response).get("solution_figure_required")),
        )
        if conflicts:
            return False
    return True


def _is_preserved_exclusion_case(request: dict, decision: Decision, verification: dict) -> bool:
    return (
        request.get("response_schema") == TRANSCRIPTION_V7_SCHEMA
        and decision.status == "needs_review"
        and decision.result is None
        and verification.get("triggered") is True
        and verification.get("verified") is False
        and verification.get("failure_kind", "rejected") == "rejected"
        and not verification.get("failure_code")
        and not verification.get("skip_reason")
        and bool(verification.get("issues"))
        and (
            (set(decision.corrections) == {"figures"} and only_figure_relations_changed(request["candidate"], decision.corrections))
            or (not decision.corrections and has_relations(request["candidate"].get("figures")))
        )
    )


def _preserved_verified_figure_correction(
    request: dict, decision: Decision, v_raw: object, verify_request: dict,
) -> dict[str, object]:
    """当二审因无关字段否决但已逐对确认重复图时，仅把排除关系保留在原图角色之上。"""
    if (
        request.get("response_schema") != TRANSCRIPTION_V7_SCHEMA
        or not verify_request.get("figure_exclusions")
        or not has_relations(decision.corrections.get("figures") or request["candidate"].get("figures"))
    ):
        return {}
    confirmed = confirmed_exclusion_pairs(v_raw, verify_request)
    if confirmed is None:
        return {}
    original_figures = request["candidate"].get("figures")
    proposed_figures = decision.corrections.get("figures", original_figures)
    if not isinstance(original_figures, list) or not isinstance(proposed_figures, list):
        return {}
    proposed_by_artifact = {
        str(row.get("artifact_id")): row
        for row in proposed_figures
        if isinstance(row, dict) and row.get("artifact_id")
    }
    preserved = []
    for row in original_figures:
        if not isinstance(row, dict) or not row.get("artifact_id"):
            return {}
        updated = deepcopy(row)
        src = proposed_by_artifact.get(str(row["artifact_id"]))
        if src is None:
            return {}
        for key in RELATION_FIELDS:
            if key in src and src[key] is not None:
                updated[key] = deepcopy(src[key])
            else:
                updated.pop(key, None)
        preserved.append(updated)
    if not only_figure_relations_changed(request["candidate"], {"figures": preserved}):
        return {}
    try:
        if _pair_set(exclusion_pairs({**request["candidate"], "figures": preserved}, request)) != _pair_set(confirmed):
            return {}
        if not _validate_preserved_figures(request, decision.response, preserved):
            return {}
    except (ReviewFailure, ValueError, TypeError, KeyError):
        return {}
    return {"figures": preserved} if preserved != original_figures else {}


def _verified_exclusion_receipts(
    request: dict, decision: Decision, *, evidence: dict, blockers: list[str],
    attempts: list[dict], verification: dict, secondary_enabled: bool,
) -> bool:
    """落盘和批准重放用同一把闸：初审提案与独立逐对二审原始回执都不可用摘要替代。"""
    try:
        if (not secondary_enabled or request.get("response_schema") != TRANSCRIPTION_V7_SCHEMA
                or not attempts or attempts[-1].get("phase") != "verify" or attempts[-1].get("status") != "received"
                or evidence.get("question_key") != request["bundle"].get("question_key")
                or review_hints(evidence) != request["bundle"].get("reprint_review", [])):
            return False
        primary = evaluate_response(_primary_receipt(attempts)["raw_result"], request, blockers=blockers)
        if (not _mapping(primary.response).get("figure_exclusions") or primary.response != decision.response
                or any(issue.get("code") == "ai_review_figure_exclusion_unconfirmed" for issue in primary.issues)):
            return False
        final = {**request["candidate"], **decision.corrections}
        match_confirmed_sources(final["figures"], evidence, request["bundle"])
        reasons = verification_reasons(request, primary)
        if "figure_exclusions" not in reasons or verification.get("reasons") != reasons or verification.get("triggered") is not True:
            return False
        if _is_preserved_exclusion_case(request, decision, verification):
            if not _validate_preserved_figures(request, primary.response, final["figures"]):
                return False
            primary_final = {**request["candidate"], **primary.corrections}
            expected = verification_expectations(request, primary_final, reasons)
            confirmed = confirmed_exclusion_pairs(attempts[-1].get("raw_result"), expected)
            return bool(confirmed and _pair_set(confirmed) == _pair_set(exclusion_pairs(final, request)))
        if (primary.status != decision.status or primary.corrections != decision.corrections
                or verification.get("verified") is not True or verification.get("issues") != []):
            return False
        expected = verification_expectations(request, final, reasons)
        return bool(expected.get("figure_exclusions") and
                    evaluate_verification_response(attempts[-1].get("raw_result"), expected)[0])
    except (ReviewFailure, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def _stored_request(record: dict) -> dict:
    request = {
        "candidate_id": record["candidate_id"], "bundle_hash": record["bundle_hash"],
        "input_content_hash": record["input_content_hash"], "candidate": record["_original_content"],
        "bundle": record["_bundle"], "images": record["_image_manifest"],
        "source_context": record["_source_context"], "content_provenance": record["_input_provenance"],
        "model": record["model"],
    }
    if "response_schema" in record:
        request["response_schema"] = record["response_schema"]
    # 历史已批准回执仍按当时的动作语义核验；任何新修正或待恢复的二审都使用整栏契约。
    if record.get("status") == "passed" and "_whole_text_actions" not in record:
        request["_legacy_text_actions"] = True
    # 组卷网审核曾允许清空非空公式索引；无标记的已批准回执按当时语义核验。
    if record.get("status") == "passed" and "_formula_index_guard" not in record:
        request["_legacy_formula_index"] = True
    return request


def current_ai_review_passed(candidate, job) -> bool:
    """验证当前内容/材料/冻结配置，不把合法系统增版误判为人工修改。

    candidate_version/result_version 只作飞行响应与审计凭据；embedding/status/系统批准
    会合法增加 ORM version。人工编辑标志、内容摘要、来源指针则必须一直保持有效。
    本函数不递归读取系统批准凭证，也不读取图片文件。
    """
    return _replay_current_ai_review(candidate, job, include_human_decisions=True)


def current_ai_review_supports_stem_formula(candidate, job) -> bool:
    """仅给框选服务重放未改动正文的旧审核；此前的人工决定不改变阅卷材料。"""
    return _replay_current_ai_review(candidate, job, include_human_decisions=False)


def stem_formula_review_source_matches(candidate, job, record: dict) -> bool:
    """确认范围缩小时，任务冻结的审核配置和原始材料身份仍须与旧审核一致。"""
    try:
        job = _replay_job(candidate, job, record, stem_only=True)
    except (BusinessError, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False
    return (
        getattr(job, "id", None) == candidate.import_job_id
        and record.get("config_fingerprint") == _configuration(job.stage_inputs)
        and bool(record.get("source_fingerprint"))
        and record["source_fingerprint"] == _material_pointer(candidate, job)
    )


def _replay_current_ai_review(candidate, job, *, include_human_decisions: bool) -> bool:
    try:
        if (not ai_review_enabled(getattr(job, "stage_inputs", None))
                or getattr(job, "cancel_requested", False) or job.status == ImportJobStatus.cancelled
                or not is_active_candidate(candidate) or _human_touched(candidate, include_decisions=include_human_decisions)
                or candidate.status in {CandidateStatus.rejected, CandidateStatus.superseded}):
            return False
        evidence = _mapping(candidate.split_evidence)
        record = _mapping(evidence.get(_NAMESPACE))
        job = _replay_job(candidate, job, record)
        if (record.get("status") != "passed" or not _record_matches(candidate, job, record)
                or not _digest(record.get("bundle_hash")) or not record.get("source_fingerprint")
                or not _record_model_valid(candidate, job, record)
                or type(record.get("candidate_version")) is not int or record["candidate_version"] < 1
                or type(record.get("result_version")) is not int
                or record["result_version"] != record["candidate_version"] + 1
                or int(candidate.version) < record["result_version"]
                or record.get("_source_context") != source_context(job)):
            return False
        frozen_wire = job.stage_inputs[_NAMESPACE].get("response_schema")
        if frozen_wire is not None and record.get("response_schema") != frozen_wire:
            return False
        original = record["_original_content"]
        if candidate_content_hash(**original) != record.get("input_content_hash"):
            return False
        request = _stored_request(record)
        blockers = [*_blockers(candidate, job), *(_problem_code(item) for item in request["bundle"].get("problems") or [])]
        if review_hints(evidence) != request["bundle"].get("reprint_review", []):
            return False
        if reference_policy(request) or pdf_consistency(request) or is_adjudicate_policy(request) or is_secondary_off(request):
            attempts = record["_attempts"]
            if not isinstance(attempts, list) or not attempts:
                return False
            decision = evaluate_response(_primary_receipt(attempts)["raw_result"], request, blockers=blockers)
            if is_adjudicate_policy(request):
                reasons = verification_reasons(request, decision)
                if reasons:
                    meta = _mapping(record.get("post_repair_verification"))
                    if (meta.get("triggered") is not True or meta.get("verified") is not True
                            or meta.get("reasons") != reasons or meta.get("issues") != []
                            or not _verified_secondary_enabled(candidate, job, record)):
                        return False
                    last = attempts[-1]
                    if not isinstance(last, dict) or last.get("phase") != "verify" or last.get("status") != "received":
                        return False
                    sec_model = meta.get("model") if isinstance(meta.get("model"), dict) else None
                    if not sec_model:
                        return False
                    sec_req = build_adjudication_replay_request(
                        request, primary_decision=decision, secondary_model=sec_model,
                        zjw_review_policy=job.stage_inputs.get("zjw_review_policy"),
                    )
                    decision, _ = evaluate_and_compose_adjudication(
                        request, decision, sec_req, last.get("raw_result"),
                        blockers=blockers, reasons=reasons,
                        thinking_level=meta.get("thinking_level"), live=False,
                    )
                if reference_policy(request):
                    check_reference_source(
                        request, evidence,
                        job.stage_outputs["zjw_questions"]["questions"][evidence["question_key"]]["bundle"],
                        {**original, **decision.corrections},
                    )
                if decision.response != record["_validated_response"]:
                    return False
            elif is_secondary_off(request):
                if decision.response != record["_validated_response"]:
                    return False
                if verification_reasons(request, decision):
                    return False
                if reference_policy(request):
                    check_reference_source(
                        request, evidence,
                        job.stage_outputs["zjw_questions"]["questions"][evidence["question_key"]]["bundle"],
                        {**original, **decision.corrections},
                    )
            else:
                if decision.response != record["_validated_response"]:
                    return False
                if reference_policy(request):
                    decision = resolve_reference_review(
                        request, decision, evidence=evidence, blockers=blockers, attempts=attempts,
                        source_bundle=job.stage_outputs["zjw_questions"]["questions"][evidence["question_key"]]["bundle"],
                        verification=_mapping(record.get("post_repair_verification")),
                        secondary_enabled=_verified_secondary_enabled(candidate, job, record),
                    )
        else:
            decision = evaluate_response(record["_validated_response"], request, blockers=blockers)
        if (decision.status != "passed" or not review_checks_match(record.get("checks"), decision.checks, request.get("response_schema")) or record.get("issues")
                or (decision.result is not None and record.get("result") != decision.result)
                or candidate_content_hash(**{**original, **decision.additions, **decision.corrections}) != content_hash_of(candidate)):
            return False
        if (request.get("response_schema") == TRANSCRIPTION_V7_SCHEMA
                and not reference_policy(request) and not is_adjudicate_policy(request) and not is_secondary_off(request)):
            reasons = verification_reasons(request, decision)
            if "figure_exclusions" in reasons:
                if not _verified_exclusion_receipts(
                    request, decision, evidence=evidence, blockers=blockers, attempts=record.get("_attempts", []),
                    verification=_mapping(record.get("post_repair_verification")),
                    secondary_enabled=_verified_secondary_enabled(candidate, job, record),
                ):
                    return False
            elif reasons:
                meta = _mapping(record.get("post_repair_verification"))
                if (meta.get("triggered") is not True or meta.get("verified") is not True
                        or meta.get("reasons") != reasons or meta.get("issues") != []
                        or (pdf_consistency(request) and not _verified_secondary_enabled(candidate, job, record))):
                    return False
                last = (record.get("_attempts") or [None])[-1]
                if not isinstance(last, dict) or last.get("phase") != "verify" or last.get("status") != "received":
                    return False
                expected = verification_expectations(request, {**original, **decision.corrections}, reasons)
                if not evaluate_verification_response(last.get("raw_result"), expected)[0]:
                    return False
        provenance = candidate_content_provenance(candidate)
        if (request["source_context"].get("presentation_policy") == PDF_LINKS
                and provenance.get("presentation") != resolve_presentation(candidate, request, decision.response)):
            return False
        if request.get("response_schema") in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA):
            # 标记与批准是同一份服务器裁决；不能删标记后仍重放 passed 凭证。
            marker = _mapping(decision.result).get(SOLUTION_REGENERATION_KEY)
            declared = _mapping(evidence.get("content_provenance"))
            if provenance.get(SOLUTION_REGENERATION_KEY) != marker or declared.get(SOLUTION_REGENERATION_KEY) != marker:
                return False
        for field, value in decision.corrections.items():
            key = _correction_provenance_key(field)
            expected = correction_provenance(field, value)
            if provenance.get(key) != expected:
                return False
            # 清空时也不能遗留伪造来源；公开投影会略去空字段，故额外核对原始记录。
            if expected is None and key in _mapping(_mapping(candidate.split_evidence).get("content_provenance")):
                return False
        replaced = {_correction_provenance_key(name) for name in decision.corrections}
        for field, entry in _mapping(record["_input_provenance"]).items():
            if field not in replaced and entry.get("source") == "ai_generated" and provenance.get(field) != entry:
                return False
        for field, value in decision.additions.items():
            entry = provenance.get(field.removesuffix("_text")) or {}
            if (entry.get("source") != "ai_generated" or entry.get("content_hash") != field_content_hash(value)
                    or entry.get("review_schema") != SCHEMA
                    or entry.get("model_name") != record["model"]["model_name"]
                    or entry.get("provider_id") != record["model"]["provider_id"]):
                return False
        return True
    except (BusinessError, ReviewFailure, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def ai_review_problem(candidate, job) -> str | None:
    """历史任务无新配置不加门禁；损坏配置、缺结论及过期结论均失败关闭。"""
    try:
        if not ai_review_enabled(getattr(job, "stage_inputs", None)):
            return None
    except (BusinessError, TypeError, ValueError):
        return "ai_review_config_invalid"
    if current_ai_review_passed(candidate, job):
        return None
    record = _mapping(_mapping(candidate.split_evidence).get(_NAMESPACE))
    if not record:
        return "ai_review_missing"
    if record.get("status") == "stale" or _human_touched(candidate):
        return "ai_review_stale"
    try:
        if not _record_matches(candidate, job, record):
            return "ai_review_stale"
    except (KeyError, TypeError, ValueError, AttributeError):
        return "ai_review_stale"
    return {"failed": "ai_review_failed", "needs_review": "ai_review_needs_review"}.get(record.get("status"), "ai_review_invalid")


_VERIFY_RETRY_CODES = {"ai_review_timeout", "ai_review_call_failed"}
_VERIFY_CURRENT_CODES = {"ai_review_model_unavailable", "ai_review_call_failed", "secondary_review_unavailable"}


def _verified_secondary_enabled(candidate, job, record: dict) -> bool:
    frozen = job.stage_inputs[_NAMESPACE]

    def enabled(binding):
        meta = record.get("post_repair_verification") or {}
        if (is_adjudicate_policy({"source_context": source_context(job)})
                or "figure_exclusions" in (meta.get("reasons") or [])
                or pdf_consistency({"source_context": source_context(job)})):
            return matches_secondary_receipt(record, binding, required="receipt_policy" in frozen)
        return bool(binding and (not record.get("_recovery_operation_id") or meta.get("model_name") == binding["model_name"]))

    operation = record.get("_recovery_operation_id")
    if operation:
        marker = _mapping(job.stage_states.get(_RECOVERY_NAMESPACE))
        for item in [marker, *marker.get("_history", [])]:
            if item.get("operation_id") == operation and item.get("mode") == "current_model_verify":
                if str(candidate.id) in item.get("verify_candidate_ids", []):
                    _validate_current_secondary(item, job)
                    return (item["input_fingerprint"] == canonical_hash(job.stage_inputs)
                            and enabled(item["secondary_review"]))
    return enabled(frozen.get("secondary_review"))


def _can_resume_verification(candidate, job, record: dict, *, current_model: bool) -> bool:
    meta = _mapping(record.get("post_repair_verification"))
    code = verification_failure_code(record)
    if (code not in (_VERIFY_CURRENT_CODES if current_model else _VERIFY_RETRY_CODES)
            or meta.get("triggered") is not True or meta.get("verified") is not False
            or meta.get("failure_kind", "technical") != "technical" or meta.get("issues") != []
            or record.get("result") is not None or not _digest(record.get("bundle_hash"))
            or not record.get("source_fingerprint") or record.get("_source_context") != source_context(job)
            or record.get("response_schema") != job.stage_inputs[_NAMESPACE].get("response_schema", TRANSCRIPTION_V6_SCHEMA)
            or not _record_model_valid(candidate, job, record)
            or type(record.get("candidate_version")) is not int or record["candidate_version"] < 1
            or type(record.get("result_version")) is not int or record["result_version"] != record["candidate_version"] + 1
            or candidate.version < record["result_version"] or record["input_content_hash"] != record["content_hash"]
            or record["_original_content"] != content_snapshot(candidate)
            or candidate_content_hash(**record["_original_content"]) != record["input_content_hash"]):
        return False
    attempts = record["_attempts"]
    if not isinstance(attempts, list) or not attempts:
        return False
    primary = _primary_receipt(attempts)
    last = attempts[-1]
    if meta.get("skip_reason"):
        if code != "secondary_review_unavailable" or meta["skip_reason"] != code or last is not primary:
            return False
    elif (last.get("phase") != "verify" or last.get("status") != "failed"
          or last.get("code") != code or "raw_result" in last):
        return False
    request = _stored_request(record)
    request["echo_token"] = review_echo_token(request)
    blockers = [*_blockers(candidate, job), *(_problem_code(p) for p in request["bundle"].get("problems") or [])]
    decision = evaluate_response(primary["raw_result"], request, blockers=blockers)
    validate_repair_corrections(decision.corrections)
    issues = record["issues"]
    return bool(
        decision.response == record["_validated_response"] and decision.status in {"passed", "needs_review"}
        and verification_reasons(request, decision) == meta.get("reasons") and meta["reasons"]
        and isinstance(issues, list) and issues
        and [_problem_code(i) for i in issues[:-1]] == [_problem_code(i) for i in decision.issues]
        and _problem_code(issues[-1]) in {code, "ai_review_post_repair_verify_failed"}
    )


def is_ai_review_retryable(candidate, job, *, current_model: bool = False) -> bool:
    """端点、计数和执行器共用真实候选条件；语义/身份/来源失败不能恢复。"""
    try:
        record = _mapping(_mapping(candidate.split_evidence).get(_NAMESPACE))
        if not ai_review_enabled(job.stage_inputs) or _write_protected(candidate) or not _record_matches(candidate, job, record):
            return False
        if record.get("status") == "needs_review":
            return _can_resume_verification(candidate, job, record, current_model=current_model)
        if not current_model and record.get("status") == "passed":
            return not current_ai_review_passed(candidate, job)
        issues = record.get("issues")
        return bool(
            record.get("status") == "failed"
            and isinstance(issues, list) and issues
            and all(_problem_code(issue) in ({"ai_review_model_unavailable", "ai_review_call_failed"}
                                             if current_model else _RECOVERABLE_FAILURES) for issue in issues)
        )
    except (BusinessError, ReviewFailure, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def _recovery_state(job) -> dict:
    return deepcopy(_mapping(_mapping(job.stage_states).get(_RECOVERY_NAMESPACE)))


def _set_recovery_state(job, state: dict) -> None:
    states = dict(job.stage_states or {})
    states[_RECOVERY_NAMESPACE] = state
    job.stage_states = states


def _validate_current_secondary(marker: dict, job) -> None:
    from app.services.imports.ai_review_config import _validate_binding

    binding = marker["secondary_review"]
    _validate_binding(binding, purpose=SECONDARY_REVIEW_PURPOSE)
    targets = marker["verify_candidate_ids"]
    if (not isinstance(targets, list) or not targets or not set(targets).issubset(marker["candidate_ids"])
            or len(targets) != len(set(targets))
            or marker["secondary_review_fingerprint"] != canonical_hash(binding)
            or binding["binding_id"] in {marker["binding"]["binding_id"], job.stage_inputs[_NAMESPACE]["binding"]["binding_id"]}):
        raise ValueError("invalid secondary review snapshot")


def _active_recovery(job) -> dict | None:
    recovery = _recovery_state(job)
    if recovery.get("status") not in {"pending", "running"}:
        return None
    try:
        operation = str(uuid.UUID(recovery["operation_id"]))
        candidates = recovery["candidate_ids"]
        if (not isinstance(candidates, list) or not candidates
                or any(not isinstance(item, str) or str(uuid.UUID(item)) != item for item in candidates)
                or len(set(candidates)) != len(candidates)
                or recovery.get("request_parameters") != {"max_attempts": 5, "retry_delay_seconds": 10}):
            raise ValueError
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ImportStageError("AI_REVIEW_RECOVERY_INVALID", "显式重审状态无效，未刷新任何调用预算", retryable=False) from exc
    if recovery.get("mode") in {"current_model_review_only", "current_model_verify"} or isinstance(recovery.get("binding"), dict):
        from app.services.imports.ai_review_config import _validate_binding
        try:
            _validate_binding(recovery.get("binding"))
            if recovery.get("mode") == "current_model_verify":
                _validate_current_secondary(recovery, job)
            if recovery.get("binding_fingerprint") != canonical_hash(recovery["binding"]):
                raise ValueError
        except (BusinessError, KeyError, TypeError, ValueError) as exc:
            raise ImportStageError("AI_REVIEW_RECOVERY_INVALID", "重审模型快照无效", retryable=False) from exc
    recovery["operation_id"] = operation
    return recovery


def _assert_recovery_current(db, job) -> None:
    # 对接恢复端点的同一防护；调用者已锁 job，此处再锁 paper，之后才锁候选。
    from app.services.imports.ai_review_recovery import assert_recovery_current_sync

    assert_recovery_current_sync(db, job)


def _recovery_target(run: _Run, candidate_id) -> bool:
    return candidate_id in run.recovery_candidate_ids


def _effective_parameters(run: _Run, candidate_id) -> dict:
    parameters = dict(run.binding["request_parameters"])
    if _recovery_target(run, candidate_id):
        parameters.update(run.recovery_parameters or {})
    return parameters


def _state(job) -> dict:
    return deepcopy(_mapping(_mapping(job.stage_states).get(_NAMESPACE)))


def _set_state(job, state: dict) -> None:
    states = dict(job.stage_states or {})
    states[_NAMESPACE] = state
    job.stage_states = states


def _assert_job(job) -> None:
    if (job is None or job.cancel_requested
            or job.status not in {ImportJobStatus.running, ImportJobStatus.queued}
            or job.current_stage != ImportJobStage.embedding
            or _mapping(_mapping(job.stage_states).get("extracting_questions")).get("status") != "succeeded"):
        raise _superseded()


def _lock_run(db, run: _Run):
    job = db.get(ImportJob, run.job_id, with_for_update=True, populate_existing=True)
    _assert_job(job)
    state = _state(job)
    if (state.get("status") != "running" or state.get("attempt_token") != run.token
            or state.get("attempt_owner") != run.owner or state.get("attempt_executor") != run.executor
            or _configuration(job.stage_inputs) != run.config_fingerprint or _job_source(job) != run.source_fingerprint):
        raise _superseded()
    if run.recovery_operation_id is not None:
        recovery = _active_recovery(job)
        if (recovery is None or recovery["operation_id"] != run.recovery_operation_id
                or tuple(uuid.UUID(item) for item in recovery["candidate_ids"]) != run.recovery_candidate_ids
                or recovery["request_parameters"] != run.recovery_parameters
                or (recovery.get("mode") == "current_model_review_only") != run.review_only
                or (bool(run.current_verify_ids) != (recovery.get("mode") == "current_model_verify"))
                or ((run.review_only or run.current_verify_ids or isinstance(recovery.get("binding"), dict))
                    and recovery.get("binding") != run.binding)
                or recovery.get("secondary_review") != run.current_secondary
                or tuple(uuid.UUID(i) for i in recovery.get("verify_candidate_ids", [])) != run.current_verify_ids):
            raise _superseded()
        _assert_recovery_current(db, job)
    return job, state


def _verify_has_blocking_error(verification: object) -> bool:
    meta = _mapping(verification)
    if meta.get("triggered") is not True or meta.get("verified") is not False:
        return False
    if meta.get("skip_reason") in {"secondary_review_unconfigured", SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF}:
        return False
    return meta.get("failure_kind") in {"technical", "invalid_response"}


def _record_has_blocking_error(record: object) -> bool:
    rec = _mapping(record)
    if rec.get("status") == "failed":
        return True
    return rec.get("status") == "needs_review" and _verify_has_blocking_error(rec.get("post_repair_verification"))


def _candidate_blocking_error(decision: Decision, post_repair_verification: dict | None) -> dict | None:
    if decision.status == "failed":
        first = _mapping(decision.issues[0]) if decision.issues else {}
        code = _problem_code(first) if first else "ai_review_internal_error"
        message = str(first.get("message") or "独立 AI 审核执行异常").strip()
        return {
            "phase": "primary_review",
            "code": code,
            "message": message,
            "retryable": code not in _CONFIRMATION_REQUIRED_REVIEW_CODES,
        }
    if decision.status == "needs_review" and _verify_has_blocking_error(post_repair_verification):
        meta = _mapping(post_repair_verification)
        code = str(meta.get("failure_code") or meta.get("skip_reason") or "ai_review_post_repair_verify_failed")
        detail = str(meta.get("error_message") or "").strip()
        if not detail and decision.issues:
            last_msg = str(_mapping(decision.issues[-1]).get("message") or "").strip()
            prefix = "二次审核未通过，已转人工核对："
            detail = last_msg.removeprefix(prefix).strip() if last_msg.startswith(prefix) else last_msg
        return {
            "phase": "secondary_review",
            "code": code,
            "message": detail or "独立二审调用或响应异常",
            "retryable": code not in _CONFIRMATION_REQUIRED_REVIEW_CODES,
        }
    return None


def _can_resume_secondary_in_pipeline(candidate, job, record: dict) -> bool:
    """常规任务重试时，若初审已收到有效回执而独立二审报错，则直接复用初审结果仅重跑二审。"""
    try:
        if (
            record.get("status") != "needs_review"
            or not _verify_has_blocking_error(record.get("post_repair_verification"))
            or record.get("schema") != SCHEMA
            or record.get("candidate_id") != str(candidate.id)
            or record.get("job_id") != str(job.id)
            or record.get("result") is not None
            or not _digest(record.get("bundle_hash"))
            or record.get("bundle_hash") != _mapping(candidate.split_evidence).get("bundle_hash")
            or not record.get("source_fingerprint")
            or record.get("source_fingerprint") != _material_pointer(candidate, job)
            or record.get("_source_context") != source_context(job)
            or record.get("response_schema") != job.stage_inputs[_NAMESPACE].get("response_schema", TRANSCRIPTION_V6_SCHEMA)
            or record.get("model") != public_model(job.stage_inputs[_NAMESPACE]["binding"])
            or record.get("input_content_hash") != record.get("content_hash")
            or record.get("content_hash") != content_hash_of(candidate)
            or record.get("_original_content") != content_snapshot(candidate)
            or candidate_content_hash(**record["_original_content"]) != record["input_content_hash"]
        ):
            return False
        attempts = record.get("_attempts")
        if not isinstance(attempts, list) or not attempts:
            return False
        primary = _primary_receipt(attempts)
        request = _stored_request(record)
        request["echo_token"] = review_echo_token(request)
        blockers = [*_blockers(candidate, job), *(_problem_code(p) for p in request["bundle"].get("problems") or [])]
        decision = evaluate_response(primary["raw_result"], request, blockers=blockers)
        validate_repair_corrections(decision.corrections)
        meta = _mapping(record.get("post_repair_verification"))
        return bool(
            decision.response == record.get("_validated_response")
            and decision.status in {"passed", "needs_review"}
            and verification_reasons(request, decision) == meta.get("reasons")
            and meta.get("reasons")
        )
    except (BusinessError, ReviewFailure, KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


def reset_failed_ai_review_for_retry(job) -> dict | None:
    """用户显式重试失败阶段时，重置失败或未完成题目的本轮审核预算，保留已通过题目进度。"""
    states = job.stage_states
    if job.current_stage is not ImportJobStage.embedding or not isinstance(states, dict):
        return None
    state = states.get(_NAMESPACE)
    if not isinstance(state, dict) or state.get("status") != "failed":
        return None
    questions = state.get("questions")
    if not isinstance(questions, dict):
        return None
    updated_questions = dict(questions)
    resets: list[dict[str, object]] = []
    for cid, q_entry in questions.items():
        if not isinstance(cid, str) or not isinstance(q_entry, dict):
            continue
        q_status = q_entry.get("status")
        if q_status in {"passed", "needs_review", "stale"} and not q_entry.get("error"):
            continue
        used = q_entry.get("model_calls", 0)
        sec_used = q_entry.get("secondary_review_calls", 0)
        resets.append({
            "candidate_id": cid,
            "previous_model_calls": used if type(used) is int else 0,
            "previous_secondary_calls": sec_used if type(sec_used) is int else 0,
        })
        cleaned = {
            k: v for k, v in q_entry.items()
            if k not in {"error", "finished_at"}
        }
        cleaned.update(
            status="pending",
            model_calls=0,
            secondary_review_calls=0,
            _attempts=[],
            retry_not_before=None,
            logical_call_id=str(uuid.uuid4()),
        )
        updated_questions[cid] = cleaned
    next_state = {
        **state,
        "questions": updated_questions,
        "attempt_token": str(uuid.uuid4()),
        "attempt_owner": None,
        "attempt_executor": None,
        "attempt_expires_at": None,
    }
    job.stage_states = {**states, _NAMESPACE: next_state}
    if not resets:
        return None
    return {
        "ai_review_budget_reset": {
            "stage": _NAMESPACE,
            "retry_count": int(job.retry_count or 0) + 1,
            "reset_question_count": len(resets),
            "questions": resets,
        }
    }


def _cached(candidate, job) -> bool:
    record = _mapping(_mapping(candidate.split_evidence).get(_NAMESPACE))
    if _record_has_blocking_error(record):
        return False
    if record.get("status") == "passed":
        return current_ai_review_passed(candidate, job)
    return record.get("status") in _TERMINAL and _record_matches(candidate, job, record)


def _review_dispatch_weight(candidate, zjw_questions: dict) -> int:
    """仅用已持久材料元数据估算，调度时不读文件或渲染。"""
    def count(items: object) -> int:
        return len(items) if isinstance(items, list) else 0

    evidence = _mapping(candidate.split_evidence)
    key = evidence.get("question_key")
    entry = _mapping(zjw_questions.get(key)) if isinstance(key, str) else {}
    bundle = _mapping(entry.get("bundle"))
    if bundle:
        assets = bundle.get("figure_assets")
        image_count = count(bundle.get("parts")) + sum(
            _mapping(asset).get("kind") != "formula_asset" for asset in (assets if isinstance(assets, list) else [])
        )
    else:
        image_count = max(count(evidence.get("part_refs")), count(_mapping(evidence.get("materials")).get("image_sha256")))
        image_count += max(count(evidence.get("figure_refs")), count(candidate.figures))
    text_chars = sum(len(getattr(candidate, field, None) or "")
                     for field in ("stem_text", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"))
    structured_chars = len(json.dumps([candidate.options_json, candidate.formulas], ensure_ascii=False))
    return 512 * image_count + text_chars + structured_chars


def _claim_run(db, job_id, *, lifetime: ExitStack, prioritize_heavy: bool = False) -> _Run | None:
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise _superseded()
    try:
        if not ai_review_enabled(job.stage_inputs):
            db.commit()
            return None
    except BusinessError as exc:
        raise ImportStageError("AI_REVIEW_CONFIG_INVALID", "AI 审核冻结配置损坏，未回退到其他模型或审核方式", retryable=False) from exc
    state = _state(job)
    if job.status is ImportJobStatus.failed and state.get("status") == "failed":
        db.commit()
        return None
    _assert_job(job)
    if state.get("status") == "running":
        if "attempt_executor" in state:
            executor = state.get("attempt_executor")
            dead = isinstance(executor, str) and executor in dead_ai_review_executors()
        else:
            owner = state.get("attempt_owner")
            dead = isinstance(owner, str) and owner in dead_instances()
        if not dead:
            # 新 run 必须证明执行者死亡；tree 死亡、超时或未知 executor 都不够。
            raise _superseded()
    recovery = _active_recovery(job)
    if recovery is not None:
        _assert_recovery_current(db, job)
    candidates = [candidate for candidate in db.scalars(
        select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)
        .order_by(QuestionCandidate.source_order, QuestionCandidate.id)
        .execution_options(populate_existing=True)
    ).all() if is_active_candidate(candidate)]
    from app.services.imports.ai_review_recovery import recovery_candidate_ids, recovery_pipeline_state

    pipeline_recovery = recovery_pipeline_state(job)
    required_candidates = (
        [row for row in candidates if row.id in recovery_candidate_ids(job)]
        if pipeline_recovery is not None and pipeline_recovery.get("status") == "succeeded"
        else candidates
    )
    if (recovery is None and state.get("status") == "succeeded" and state.get("config_fingerprint") == _configuration(job.stage_inputs)
            and state.get("source_fingerprint") == _job_source(job)
            and all(_write_protected(candidate) or _cached(candidate, job) for candidate in required_candidates)):
        db.commit()
        return None
    if _mapping(_mapping(job.stage_states).get("embedding")).get("status") == "running":
        raise _superseded()
    if prioritize_heavy:
        zjw_questions = _mapping(_mapping(_mapping(job.stage_outputs).get("zjw_questions")).get("questions"))
        # 稳定排序沿用 source_order / id 作为同权重的顺序。
        candidates.sort(key=lambda row: -_review_dispatch_weight(row, zjw_questions))
    binding = deepcopy(recovery["binding"] if recovery and isinstance(recovery.get("binding"), dict)
                       else job.stage_inputs[_NAMESPACE]["binding"])
    executor, fd = register_ai_review_executor()
    lifetime.callback(_close_executor, fd)
    now, token, owner = _now(), str(uuid.uuid4()), attempt_owner()
    state.update(
        schema=SCHEMA, status="running", attempt_token=token, attempt_owner=owner, attempt_executor=executor,
        attempt_expires_at=(now + timedelta(seconds=float(binding["request_parameters"]["timeout_seconds"]) + 30)).isoformat(),
        started_at=now.isoformat(), finished_at=None,
        config_fingerprint=_configuration(job.stage_inputs), source_fingerprint=_job_source(job),
        questions=deepcopy(_mapping(state.get("questions"))), question_count=len(candidates), finished_count=0,
    )
    _set_state(job, state)
    if recovery is not None:
        recovery.update(status="running", started_at=recovery.get("started_at") or now.isoformat(),
                        attempt_token=token, finished_at=None)
        _set_recovery_state(job, recovery)
    run = _Run(job.id, token, owner, executor, state["config_fingerprint"], state["source_fingerprint"],
               binding, tuple(row.id for row in candidates),
               recovery["operation_id"] if recovery else None,
               tuple(uuid.UUID(item) for item in recovery["candidate_ids"]) if recovery else (),
               deepcopy(recovery["request_parameters"]) if recovery else None,
               bool(recovery and recovery.get("mode") == "current_model_review_only"),
               secondary_review=deepcopy(job.stage_inputs[_NAMESPACE].get("secondary_review")),
               secondary_review_skip_reason=job.stage_inputs[_NAMESPACE].get("secondary_review_skip_reason"),
               current_verify_ids=tuple(uuid.UUID(i) for i in (recovery or {}).get("verify_candidate_ids", [])),
               current_secondary=deepcopy((recovery or {}).get("secondary_review")),
               pdf_guarded=pdf_consistency({"source_context": source_context(job)}))
    # Register before commit: a connection failure may follow a successful DB commit.
    # ExitStack unwinds CAS cleanup before closing the executor's lifetime fd.
    lifetime.push(lambda *error: _cleanup_run(db, run, *error))
    db.commit()
    return run


def _mark_progress(
    state: dict,
    candidate_id,
    *,
    status: str,
    reason: str | None = None,
    blocking_error: dict | None = None,
) -> None:
    questions = _mapping(state.get("questions"))
    entry = dict(_mapping(questions.get(str(candidate_id))))
    entry.update(status="failed" if blocking_error is not None else status, finished_at=_now().isoformat())
    if reason:
        entry["reason"] = reason
    if blocking_error is not None:
        entry["error"] = deepcopy(blocking_error)
    else:
        entry.pop("error", None)
    questions[str(candidate_id)] = entry
    state["questions"] = questions
    if blocking_error is None:
        state["finished_count"] = int(state.get("finished_count", 0)) + 1


def _claim_candidate(db, run: _Run, candidate_id) -> _Claim | None:
    job, state = _lock_run(db, run)
    candidate = db.get(QuestionCandidate, candidate_id, with_for_update=True, populate_existing=True)
    if (candidate is None or candidate.import_job_id != run.job_id or _write_protected(candidate)
            or (run.recovery_operation_id and db.scalar(select(PaperQuestion.id).where(
                PaperQuestion.candidate_id == candidate_id).limit(1)) is not None)):
        _mark_progress(state, candidate_id, status="stale", reason="candidate_protected")
        _set_state(job, state)
        db.commit()
        return None
    evidence = _mapping(candidate.split_evidence)
    record = _mapping(evidence.get(_NAMESPACE))
    target = _recovery_target(run, candidate_id)
    same_operation = target and record.get("_recovery_operation_id") == run.recovery_operation_id
    isolated = _mapping(_mapping(state.get("questions")).get(str(candidate_id))).get("isolated_failure")
    if run.recovery_operation_id is None and isolated and _record_matches(candidate, job, record):
        # 已隔离转人工的题只由显式重审处理；流水线重入再领取会改写失败原因并消耗审核预算。
        state["finished_count"] = int(state.get("finished_count", 0)) + 1
        _set_state(job, state)
        db.commit()
        return None
    if _cached(candidate, job) and (not target or same_operation):
        _mark_progress(state, candidate_id, status=record["status"])
        _set_state(job, state)
        db.commit()
        return None
    pipeline_resume = (
        run.recovery_operation_id is None
        and _can_resume_secondary_in_pipeline(candidate, job, record)
    )
    resume = (target and record.get("status") == "needs_review") or pipeline_resume
    current_model = run.review_only or bool(run.current_verify_ids)
    if run.recovery_operation_id is not None and (
        not target or not is_ai_review_retryable(candidate, job, current_model=current_model)
        or (current_model and resume != (candidate_id in run.current_verify_ids))
    ):
        # 显式恢复不能顺带重审原来 passed/needs_review 或新出现的未选中候选。
        _mark_progress(state, candidate_id, status="stale", reason="not_recovery_target")
        _set_state(job, state)
        db.commit()
        return None
    content_hash, source = content_hash_of(candidate), _material_pointer(candidate, job)
    fingerprint_input = {"config": run.config_fingerprint, "source": source,
                         "bundle": evidence.get("bundle_hash"), "content": content_hash}
    if target:
        fingerprint_input["_recovery_operation_id"] = run.recovery_operation_id
    fingerprint = canonical_hash(fingerprint_input)
    questions = _mapping(state.get("questions"))
    previous = _mapping(questions.get(str(candidate.id)))
    reused = previous.get("input_fingerprint") == fingerprint
    if (target and previous.get("_recovery_operation_id") == run.recovery_operation_id and not reused):
        _mark_progress(state, candidate_id, status="stale", reason="recovery_input_changed")
        _set_state(job, state)
        db.commit()
        return None
    calls = int(previous.get("model_calls", 0)) if reused else 0
    secondary_calls = int(previous.get("secondary_review_calls", 0)) if reused else 0
    attempts_history = deepcopy(previous.get("_attempts", [])) if reused else []
    if (reused and previous.get("attempt_token") != run.token
            and not run.pdf_guarded and job.stage_inputs.get("zjw_review_policy") == ZJW_REVIEW_POLICY
            and calls == len(attempts_history) + 1
            and sum(1 for a in attempts_history if isinstance(a, dict) and a.get("reclaimed")) < 2
            and not any(isinstance(a, dict) and a.get("retry_action") == "stop" for a in attempts_history)):
        verify_recorded = sum(1 for a in attempts_history if isinstance(a, dict) and a.get("phase") == "verify")
        open_secondary = verify_recorded < secondary_calls
        has_primary_received = any(
            isinstance(a, dict) and not a.get("phase") and a.get("status") == "received"
            for a in attempts_history
        )
        if open_secondary and resume:
            attempts_history.append({
                "number": calls, "phase": "verify", "status": "failed", "code": "ai_review_interrupted",
                "reason": ReviewReason.UNKNOWN_RECEIPT.value, "retry_action": "backoff", "reclaimed": True,
            })
        elif (not open_secondary and not has_primary_received
              and not any(isinstance(a, dict) and a.get("retry_action") == "correct" for a in attempts_history)):
            attempts_history.append({
                "number": calls, "status": "failed", "code": "ai_review_interrupted",
                "reason": ReviewReason.UNKNOWN_RECEIPT.value, "retry_action": "backoff", "reclaimed": True,
            })
    entry = {
        "candidate_version": int(candidate.version), "input_content_hash": content_hash,
        "bundle_hash": evidence.get("bundle_hash"), "config_fingerprint": run.config_fingerprint,
        "input_fingerprint": fingerprint, "status": "running", "attempt_token": run.token,
        "model_calls": calls,
        "secondary_review_calls": secondary_calls,
        "logical_call_id": previous.get("logical_call_id") if reused else str(uuid.uuid4()),
        "started_at": previous.get("started_at", _now().isoformat()) if reused else _now().isoformat(),
        "_attempts": attempts_history,
        "retry_not_before": previous.get("retry_not_before") if reused else None,
    }
    if target:
        entry["_recovery_operation_id"] = run.recovery_operation_id
        entry["request_parameters"] = deepcopy(run.recovery_parameters)
    if not entry["logical_call_id"]:
        entry["logical_call_id"] = str(uuid.uuid4())
    questions[str(candidate.id)] = entry
    state["questions"] = questions
    _set_state(job, state)
    feedback = None
    if (run.pdf_guarded and can_retry_primary(entry)
            and entry["_attempts"][-1].get("retry_action") == "correct"):
        # 原始模型输出不写入公开进度；恢复只沿用固定、无原文的诊断。
        feedback = "上次响应未通过格式校验。请逐字段核对证据、类型和图片 ID，输出完整合法的 JSON。"
    if job.stage_inputs.get("zjw_review_policy") == ZJW_REVIEW_POLICY and entry["_attempts"]:
        last = entry["_attempts"][-1]
        if isinstance(last, dict) and last.get("retry_action") == "correct":
            feedback = _correction_hint(last)
    primary_binding = None
    if resume:
        if pipeline_resume:
            primary_binding = deepcopy(job.stage_inputs[_NAMESPACE]["binding"])
        else:
            primary_binding = deepcopy(_record_binding(candidate, job, record))
            if (
                not (record.get("_primary_operation_id") or record.get("_recovery_operation_id"))
                and _valid_live_public_model(record.get("model"))
            ):
                primary_binding.update(record["model"])
    claim = _Claim(candidate.id, int(candidate.version), content_hash, evidence.get("bundle_hash"),
                   evidence.get("question_key"), source, fingerprint, content_snapshot(candidate), tuple(_blockers(candidate, job)),
                   feedback, deepcopy(_primary_receipt(record["_attempts"])) if resume else None,
                   primary_binding)
    db.commit()
    return claim


def _matches_claim(candidate, job, claim: _Claim) -> bool:
    evidence = _mapping(candidate.split_evidence) if candidate is not None else {}
    return bool(
        candidate is not None and candidate.import_job_id == job.id and not _write_protected(candidate)
        and int(candidate.version) == claim.version and content_hash_of(candidate) == claim.content_hash
        and evidence.get("bundle_hash") == claim.bundle_hash and evidence.get("question_key") == claim.question_key
        and _material_pointer(candidate, job) == claim.source_fingerprint
    )


def _prepare(db, run: _Run, claim: _Claim, *, injected: bool):
    # 已释放领取锁；文件校验/模型加载只有独立读事务，不在行锁里进行。
    job = db.get(ImportJob, run.job_id, populate_existing=True)
    _assert_job(job)
    try:
        candidate = db.get(QuestionCandidate, claim.candidate_id, populate_existing=True)
    except StaleDataError as exc:
        # 重读时 ORM 也可能先于显式 version 比较发现并发人工修改。
        raise _CandidateChanged from exc
    if not _matches_claim(candidate, job, claim):
        raise _CandidateChanged
    if not claim.source_fingerprint:
        raise ReviewFailure("ai_review_source_invalid", "本题当前来源材料或确认版本无效")
    request = prepare_request(db, job, candidate, binding=getattr(claim, "primary_binding", None) or run.binding)
    if getattr(claim, "primary_attempt", None) is not None:
        record = candidate.split_evidence[_NAMESPACE]
        if (request["bundle"] != record["_bundle"] or image_manifest(request) != record["_image_manifest"]
                or request["source_context"] != record["_source_context"]):
            raise ReviewFailure("ai_review_source_changed", "复核材料与初审不一致，请人工核对")
        db.commit()
        return request, None
    if is_zjw_manual_candidate(candidate) and manual_content_missing(candidate):
        request["manual_content_required"] = True
        request["manual_content_message"] = _manual_content_message(candidate)
        db.commit()
        return request, None
    model = None
    if not injected:
        try:
            model = load_frozen_model(
                db,
                run.binding,
                purpose=REVIEW_PURPOSE,
                images=True,
                review_pipeline=(job.stage_inputs or {}).get("pipeline_version"),
            )
        except BusinessError as exc:
            raise ReviewFailure("ai_review_model_unavailable", exc.message) from exc
        request["model"] = {
            **(_mapping(request.get("model")) or {}),
            "purpose": REVIEW_PURPOSE,
            "binding_id": str(model.binding_id),
            "config_version": model.config_version,
            "provider_id": str(model.provider_id),
            "model_name": model.model_name,
        }
    else:
        active = db.scalar(
            select(ModelBinding).where(
                ModelBinding.purpose == REVIEW_PURPOSE,
                ModelBinding.status == ModelBindingStatus.active,
            )
        )
        binding = active if active is not None else db.get(
            ModelBinding, uuid.UUID(str(run.binding["binding_id"])), populate_existing=True
        )
        if binding is None or not binding.is_enabled:
            raise ReviewFailure("ai_review_model_unavailable", "独立审核模型未配置或已停用")
    db.commit()
    return request, model


def _locked_claim(db, run: _Run, claim: _Claim):
    job, state = _lock_run(db, run)
    try:
        candidate = db.get(QuestionCandidate, claim.candidate_id, with_for_update=True, populate_existing=True)
    except StaleDataError as exc:
        raise _CandidateChanged from exc
    if (not _matches_claim(candidate, job, claim)
            or (run.recovery_operation_id and db.scalar(select(PaperQuestion.id).where(
                PaperQuestion.candidate_id == claim.candidate_id).limit(1)) is not None)):
        raise _CandidateChanged
    entry = state["questions"][str(claim.candidate_id)]
    if entry.get("attempt_token") != run.token or entry.get("input_fingerprint") != claim.input_fingerprint:
        raise _superseded()
    return job, state, entry


def _wait_to_retry(db, run: _Run, claim: _Claim) -> None:
    _, _, entry = _locked_claim(db, run, claim)
    deadline = entry.get("retry_not_before")
    seconds = max(0.0, (datetime.fromisoformat(deadline) - _now()).total_seconds()) if deadline else 0.0
    # 等待不持有任何行锁/读取事务；恢复时沿用已持久化的失败后时间点。
    db.commit()
    if seconds:
        time.sleep(seconds)
    # 随后的 _reserve 会重新锁定 job/paper/candidate，并复核取消、token、素材和 version。


def _retry_delay(run: _Run, claim: _Claim, code: str | None) -> float:
    if code in {"ai_review_timeout", "ai_review_call_failed"}:
        return float(_effective_parameters(run, claim.candidate_id).get("retry_delay_seconds", 0))
    return 0.0


def _note_attempt(db, run: _Run, claim: _Claim, attempt: dict, *, retry: bool) -> None:
    job, state, entry = _locked_claim(db, run, claim)
    # run 状态经 DTO 公开，只保存固定码；模型原文仅留在候选 record 的私有 _attempts。
    entry["_attempts"] = [*entry.get("_attempts", []), {key: value for key, value in attempt.items() if key not in {"raw_result", "failure_message"}}]
    delay = attempt.get("retry_delay_seconds", _retry_delay(run, claim, attempt.get("code"))) if retry else 0.0
    entry["retry_not_before"] = (_now() + timedelta(seconds=delay)).isoformat() if delay else None
    _set_state(job, state)
    db.commit()


def _reserve(db, run: _Run, claim: _Claim, *, secondary: bool = False) -> tuple[int, uuid.UUID]:
    _wait_to_retry(db, run, claim)
    job, state, entry = _locked_claim(db, run, claim)
    calls = int(entry.get("model_calls", 0))
    secondary_calls = int(entry.get("secondary_review_calls", 0))
    if secondary:
        binding = _secondary_binding(run, claim)
        assert binding is not None
        params = binding["request_parameters"]
        if secondary_calls:
            history = entry.get("_attempts") or []
            last = history[-1] if history else {}
            valid_last = (
                len(history) == calls
                and last.get("phase") == "verify"
                and last.get("status") == "failed"
                and (
                    last.get("retry_action") == "backoff"
                    or (
                        last.get("retry_action") == "correct"
                        and last.get("code") == "ai_review_invalid_response"
                        and sum(
                            1 for a in history
                            if isinstance(a, dict) and a.get("phase") == "verify" and a.get("retry_action") == "correct"
                        ) == 1
                    )
                )
            )
            if not valid_last:
                raise ReviewFailure("ai_review_receipt_unknown", "二审调用尚未确认，未重复发送")
        used = secondary_calls
    else:
        params = _effective_parameters(run, claim.candidate_id)
        used = calls - secondary_calls
        if run.pdf_guarded and calls and not can_retry_primary(entry):
            raise ReviewFailure("ai_review_receipt_unknown", "审核已预占、已收结果或送达不明，未重复发送")
        if job.stage_inputs.get("zjw_review_policy") == ZJW_REVIEW_POLICY and calls:
            # 预占后失联、已收结果但未写回、进入二审后崩溃都不能从头再扣费。
            history = entry.get("_attempts") or []
            if (secondary_calls or len(history) != calls or not history
                    or any(not isinstance(a, dict) or a.get("number") != number or a.get("status") != "failed"
                           for number, a in enumerate(history, 1))
                    or history[-1].get("retry_action") not in {"correct", "backoff"}
                    or (history[-1]["retry_action"] == "correct" and not _correction_hint(history[-1]))
                    or any(a.get("retry_action") != "backoff" for a in history[:-1])):
                raise ReviewFailure("ai_review_receipt_unknown", "审核预占未闭环或不可重试，未重新派发")
    if used >= params["max_attempts"]:
        raise ReviewFailure("ai_review_budget_exhausted", "本题审核调用次数已用尽，请人工核对或显式重新审核")
    entry["model_calls"] = calls + 1
    if secondary:
        entry["secondary_review_calls"] = used + 1
    entry["retry_not_before"] = None
    state["attempt_expires_at"] = (_now() + timedelta(seconds=float(params["timeout_seconds"]) + 30)).isoformat()
    _set_state(job, state)
    logical_call_id = uuid.UUID(entry["logical_call_id"])
    if secondary:
        logical_call_id = uuid.uuid5(logical_call_id, SECONDARY_REVIEW_PURPOSE)
    db.commit()
    return calls + 1, logical_call_id


def _effective_base_thinking_level(run: _Run, model, current_level: str | None) -> str | None:
    for candidate in (
        current_level,
        getattr(model, "thinking_level", None),
        getattr(model, "default_thinking_level", None),
        _mapping(run.binding.get("request_parameters")).get("thinking_level"),
    ):
        if isinstance(candidate, str) and candidate and candidate != "inherit":
            return candidate
    return None


def _next_thinking_level(run: _Run, model, current_level: str | None) -> str | None:
    base = _effective_base_thinking_level(run, model, current_level)
    supported = _mapping(run.binding.get("model_capabilities")).get("thinking_levels")
    return escalated_thinking_level(base, supported if isinstance(supported, list) else None)


def _secondary_binding(run, claim):
    return run.current_secondary if claim.candidate_id in run.current_verify_ids else run.secondary_review


def _prepare_secondary_review(db, run: _Run, claim: _Claim, request, decision, reasons, *, injected=False):
    if is_secondary_off(request):
        raise ReviewFailure(SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF, "导入自动二次审核已关闭，重复图排除请人工核对")
    binding = _secondary_binding(run, claim)
    model = None
    if not injected:
        snapshot = binding if isinstance(binding, dict) else {
            "purpose": SECONDARY_REVIEW_PURPOSE,
            "requested_purpose": SECONDARY_REVIEW_PURPOSE,
            "request_parameters": {},
            "provider_version": 1,
            "process_policy_version": 1,
        }
        try:
            model = load_frozen_model(db, snapshot, purpose=SECONDARY_REVIEW_PURPOSE, images=True)
        except (BusinessError, SplitModelError) as exc:
            if binding is None:
                raise ReviewFailure(run.secondary_review_skip_reason or "secondary_review_unconfigured", "二次审核未启用，已转人工核对") from exc
            raise ReviewFailure("secondary_review_unavailable", str(getattr(exc, "message", None) or "二次审核配置不可用，已转人工核对")) from exc
    elif binding is None:
        raise ReviewFailure(run.secondary_review_skip_reason or "secondary_review_unconfigured", "二次审核未启用，已转人工核对")
    max_input_chars = (
        int(model.max_input_chars)
        if model is not None
        else int(_mapping(_mapping(binding).get("request_parameters")).get("max_input_chars") or 24000)
    )
    if model is not None:
        secondary_model = {
            "purpose": SECONDARY_REVIEW_PURPOSE,
            "binding_id": str(model.binding_id),
            "config_version": model.config_version,
            "provider_id": str(model.provider_id),
            "model_name": model.model_name,
        }
    else:
        secondary_model = {**public_model(binding), "purpose": SECONDARY_REVIEW_PURPOSE}
    if is_adjudicate_policy(request):
        verify_request = build_adjudication_request(
            request,
            primary_decision=decision,
            reasons=reasons,
            max_input_chars=max_input_chars,
            secondary_model=secondary_model,
        )
        if _mapping(_mapping(binding).get("model_capabilities")).get("supports_json_schema") is True:
            verify_request["_supports_json_schema"] = True
    else:
        verify_request = build_verification_request(
            {**request, "_max_input_chars": max_input_chars},
            original=claim.original, corrections=decision.corrections, reasons=reasons,
            primary_issues=decision.issues, primary_fields=(decision.response or {}).get("fields"),
        )
        verify_request["model"] = secondary_model
    level = getattr(model, "thinking_level", None) or getattr(model, "default_thinking_level", None)
    return verify_request, model, level


def _evaluate_secondary_response(
    request: dict,
    primary_decision: Decision,
    verify_request: dict,
    v_raw: object,
    *,
    blockers: list[str],
    reasons: list[str],
    thinking_level: str | None,
    live: bool,
) -> tuple[Decision, dict]:
    if verify_request.get("adjudication_mode") == SECONDARY_REVIEW_POLICY_ADJUDICATE:
        return evaluate_and_compose_adjudication(
            request,
            primary_decision,
            verify_request,
            v_raw,
            blockers=blockers,
            reasons=reasons,
            thinking_level=thinking_level,
            live=live,
        )
    verified, v_issues = evaluate_verification_response(v_raw, verify_request)
    return _resolve_verify_outcome(
        request, primary_decision, v_raw=v_raw, verify_request=verify_request,
        reasons=reasons, thinking_level=thinking_level,
        verified=verified, issues=v_issues,
    )


_VERIFY_TECHNICAL_CODES = frozenset({
    "ai_review_timeout", "ai_review_call_failed", "ai_review_model_unavailable",
    "secondary_review_unavailable", "secondary_review_unconfigured",
    "ai_review_budget_exhausted", "ai_review_receipt_unknown",
})


def _apply_verify_outcome(
    decision: Decision,
    *,
    reasons: list[str],
    thinking_level: str | None,
    verified: bool,
    issues: list[dict[str, str]],
    error_message: str | None = None,
    failure_code: str | None = None,
    skip_reason: str | None = None,
    preserved_corrections: dict[str, object] | None = None,
) -> tuple[Decision, dict]:
    meta: dict[str, object] = {
        "triggered": True,
        "reasons": list(reasons),
        "verified": bool(verified),
        "thinking_level": thinking_level,
        "issues": list(issues),
    }
    if verified:
        return decision, meta
    effective_code = failure_code or skip_reason
    meta["failure_kind"] = (
        "technical" if effective_code in _VERIFY_TECHNICAL_CODES
        else "invalid_response" if effective_code else "rejected"
    )
    if effective_code is not None:
        meta["failure_code"] = effective_code
    if skip_reason is not None:
        meta["skip_reason"] = skip_reason
    if error_message is not None:
        meta["error_message"] = error_message
    detail = error_message or "; ".join(
        f"{item.get('field', 'transcription')}: {item.get('message', '')}" for item in issues[:3]
    ) or "修后二轮复核未通过"
    # 二轮否决后清空未确认的 corrections/additions/result，避免 _save() 误执行门禁消解、
    # 写入 solution_regeneration_required 或向前端暴露未落盘的 applied_corrections。
    # 仅保留已逐对独立确认的重复图排除关系。
    downgraded = replace(
        decision,
        status="needs_review",
        corrections=deepcopy(preserved_corrections) if preserved_corrections else {},
        additions={},
        result=None,
        issues=[
            *decision.issues,
            {"code": skip_reason or "ai_review_post_repair_verify_failed", "message": f"二次审核未通过，已转人工核对：{detail}"},
        ],
    )
    return downgraded, meta


def _resolve_verify_outcome(
    request: dict,
    decision: Decision,
    *,
    v_raw: object,
    verify_request: dict,
    reasons: list[str],
    thinking_level: str | None,
    verified: bool,
    issues: list[dict[str, str]],
) -> tuple[Decision, dict]:
    preserved = (
        {} if verified
        else _preserved_verified_figure_correction(request, decision, v_raw, verify_request)
    )
    return _apply_verify_outcome(
        decision, reasons=reasons, thinking_level=thinking_level,
        verified=verified, issues=issues, preserved_corrections=preserved,
    )


def _review_transport(run: _Run, model, request: dict) -> str:
    if (request.get("adjudication_mode") == SECONDARY_REVIEW_POLICY_ADJUDICATE
            and request.get("response_schema") == TRANSCRIPTION_V7_SCHEMA
            and request.get("_supports_json_schema") is True
            and model.api_style in NATIVE_SCHEMA_API_STYLES):
        return "json_schema"
    if (request.get("schema") == SCHEMA and request.get("response_schema") == TRANSCRIPTION_V7_SCHEMA
            and _mapping(run.binding.get("model_capabilities")).get("supports_json_schema") is True
            and model.api_style in NATIVE_SCHEMA_API_STYLES):
        return "json_schema"
    return "json_object"


def _message_text(content: object) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text" and isinstance(item.get("text"), str)
        ]
        return "\n".join(part.strip() for part in parts if part.strip())
    return ""


def _transport_messages(messages: list[dict]) -> list[dict]:
    """将 system/developer 审查规范折叠进首条 user 消息，避免代理降级替换 system 时丢失契约。"""
    if not isinstance(messages, list) or not messages:
        return messages
    system_chunks: list[str] = []
    other_messages: list[dict] = []
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") in {"system", "developer"}:
            text = _message_text(msg.get("content"))
            if text:
                system_chunks.append(text)
        else:
            other_messages.append(msg)
    if not system_chunks:
        return messages
    user_index = next(
        (idx for idx, msg in enumerate(other_messages) if isinstance(msg, dict) and msg.get("role") == "user"),
        None,
    )
    if user_index is None:
        return messages
    merged_system = "\n\n".join(system_chunks)
    prefix = {"type": "text", "text": merged_system}
    target = dict(other_messages[user_index])
    content = target.get("content")
    if isinstance(content, list):
        target["content"] = [prefix, *content]
    elif isinstance(content, str):
        target["content"] = [prefix, {"type": "text", "text": content}] if content else [prefix]
    else:
        return messages
    result = list(other_messages)
    result[user_index] = target
    return result


def _network_review(
    run: _Run, model, request: dict, logical_call_id: uuid.UUID,
    *, thinking_level_override: str | None = None,
):
    effective_thinking = (
        thinking_level_override
        if thinking_level_override is not None
        else getattr(model, "thinking_level", None)
    )

    async def invoke():
        secondary = request.get("schema") == POST_REPAIR_VERIFY_SCHEMA
        is_adjudicate = secondary and request.get("adjudication_mode") == SECONDARY_REVIEW_POLICY_ADJUDICATE
        role = SECONDARY_REVIEW_PURPOSE if secondary else REVIEW_PURPOSE
        scoped = (not secondary or is_adjudicate) and request.get("zjw_review_policy") == ZJW_REVIEW_POLICY
        response_format = _review_transport(run, model, request)
        if response_format == "json_schema":
            response_format = StrictJsonSchema(
                TRANSCRIPTION_V7_SCHEMA, transcription_v7_native_schema(
                    allow_exclusions=supports_exclusions(request), check_solution_figure=pdf_consistency(request),
                    presentation=(request.get("source_context") or {}).get("presentation_policy") == PDF_LINKS,
                ),
            )
        payload = await get_model_http_gateway().chat(
            api_url=model.api_url, api_key=model.api_key, model=model.model_name,
            messages=_transport_messages(request["messages"]),
            temperature=model.temperature, top_p=model.top_p, max_output_tokens=model.max_output_tokens,
            response_format=response_format, api_path=model.api_path,
            timeout_seconds=model.timeout_seconds if secondary else float(run.binding["request_parameters"]["timeout_seconds"]),
            api_style=model.api_style, custom_headers=model.custom_headers,
            default_thinking_level=model.default_thinking_level,
            **({"thinking_level": effective_thinking} if effective_thinking else {}),
            context=ModelCallContext(role=role, purpose=role, provider_id=model.provider_id, binding_id=model.binding_id,
                                   revision_id=model.revision_id, task_id=run.job_id, logical_call_id=logical_call_id,
                                   allow_fallback=not scoped and not secondary and not getattr(run, "pdf_guarded", False)),
        )
        try:
            from app.services.zjw.question_response import normalize_finish_reason

            if not isinstance(payload, dict):
                raise ValueError
            if payload.get("status") == "failed" or payload.get("error") is not None:
                raise ReviewFailure("ai_review_call_failed", "AI 审核上游报告调用失败")
            choices = payload["choices"]
            if not isinstance(choices, list) or len(choices) != 1:
                raise ValueError
            finish = normalize_finish_reason(choices[0].get("finish_reason"))
            if isinstance(finish, str) and finish.strip().lower() == "failed":
                raise ReviewFailure("ai_review_call_failed", "AI 审核上游报告调用失败")
            if scoped or getattr(run, "pdf_guarded", False) or isinstance(response_format, StrictJsonSchema):
                if choices[0]["message"].get("refusal") or finish == "content_filter":
                    raise ReviewFailure("ai_review_invalid_response", "原生结构化审核被上游拒答",
                                        reason=ReviewReason.REFUSAL)
                if finish in ("length", "incomplete") or payload.get("status") == "incomplete":
                    raise ReviewFailure("ai_review_invalid_response", "原生结构化审核输出被截断",
                                        diagnostic="请精简证据并输出完整 JSON。", reason=ReviewReason.TRUNCATED)
            if finish not in (None, "stop") or payload.get("status") == "incomplete":
                raise ValueError
            content = choices[0]["message"]["content"]
            if not isinstance(content, (str, dict)) or (scoped and isinstance(content, str) and not content.strip()):
                raise ValueError
            return content
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            raise ReviewFailure(
                "ai_review_invalid_response", "AI 审核响应为空、被截断或格式无效",
                diagnostic="上一轮响应为空或未完整结束。请精简证据并输出完整 JSON，避免截断。",
                reason=ReviewReason.ENVELOPE,
            ) from exc

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(invoke())
    raise ReviewFailure("ai_review_config_invalid", "同步审核入口不能在事件循环内执行")


def _call_failure(exc: Exception) -> ReviewFailure:
    failure = _public_failure(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        failure.upstream_unavailable = status in UPSTREAM_UNAVAILABLE_STATUSES
        if status == 429:
            failure.reason = ReviewReason.RATE
            failure.retry_after_seconds = extract_retry_after_seconds(exc)
        elif status in (401, 402, 403):
            failure.reason = ReviewReason.AUTH
        elif status == 413:
            failure.reason = ReviewReason.CAPACITY
        elif 400 <= status < 500 and status != 408:
            failure.reason = ReviewReason.PROTOCOL
        else:
            failure.reason = ReviewReason.UNKNOWN_RECEIPT
    elif isinstance(exc, (httpx.ConnectTimeout, ConnectionRefusedError)):
        failure.reason = ReviewReason.NOT_SENT
    elif isinstance(exc, httpx.PoolTimeout):
        failure.reason = ReviewReason.POOL
    elif isinstance(exc, (TimeoutError, httpx.TransportError, ConnectionError, json.JSONDecodeError, UnicodeDecodeError)) or (
            isinstance(exc, ValueError) and str(exc) in TRANSIENT_STREAM_ERROR_CODES):
        failure.reason = ReviewReason.UNKNOWN_RECEIPT
    return failure

def _public_failure(exc: Exception) -> ReviewFailure:
    if isinstance(exc, (TimeoutError, httpx.TimeoutException)):
        return ReviewFailure("ai_review_timeout", "AI 审核调用超时")
    if isinstance(exc, ValueError) and str(exc) in TRANSIENT_STREAM_ERROR_CODES:
        return ReviewFailure("ai_review_call_failed", "AI 审核上游流式响应错误或中断")
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return ReviewFailure("ai_review_invalid_response", "AI 审核响应格式无效",
                             diagnostic=JSON_ESCAPE_DIAGNOSTIC)
    if isinstance(exc, ValueError) and str(exc) == "response_too_large":
        return ReviewFailure("ai_review_invalid_response", "AI 审核响应超过大小限制",
                             diagnostic="请精简证据，输出完整的 JSON 对象。")
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in {400, 401, 403, 404, 405, 422}:
            return ReviewFailure("ai_review_model_unavailable", f"冻结的审核模型返回 HTTP {status}，请求或认证不可用，请检查配置")
        return ReviewFailure("ai_review_call_failed", f"独立审核上游返回 HTTP {status}（不会自动切换其他模型）")
    if isinstance(exc, (httpx.HTTPError, OSError)):
        return ReviewFailure("ai_review_call_failed", "AI 审核网络调用失败")
    if isinstance(exc, (BusinessError, ValueError, TypeError, KeyError)):
        return ReviewFailure("ai_review_config_invalid", "AI 审核调用配置无效，请检查配置")
    return ReviewFailure("ai_review_internal_error", "AI 审核执行异常，请检查服务后重试")
    return ReviewFailure("ai_review_internal_error", "AI 审核执行异常，请人工核对并检查服务")


def _mark_changed(db, run: _Run, claim: _Claim) -> None:
    db.rollback()
    job, state = _lock_run(db, run)
    _mark_progress(state, claim.candidate_id, status="stale", reason="candidate_changed")
    _set_state(job, state)
    db.commit()


def _original_provenance(candidate, original: dict) -> dict:
    # 失效来源也保留原声明供人工核对；不能丢失后在下一次审核中重签成 original。
    provenance = deepcopy(_mapping(_mapping(candidate.split_evidence).get("content_provenance")))
    provenance.update(candidate_content_provenance(candidate))
    for field in ("answer", "solution", "notes"):
        value = original.get(f"{field}_text")
        prior = _mapping(_mapping(candidate.split_evidence).get("content_provenance")).get(field)
        if isinstance(value, str) and value and field not in provenance and prior is None:
            provenance[field] = {"source": "original", "content_hash": field_content_hash(value)}
    return provenance


def _correction_provenance_key(field: str) -> str:
    return "options" if field == "options_json" else field.removesuffix("_text")


def _apply_transcription_corrections(
    db, candidate, evidence: dict, provenance: dict, decision: Decision, *, request: dict,
) -> None:
    """只在保存事务围栏内写入服务端已经裁决的完整替换；不创建生成/人工凭证。"""
    for field, value in decision.corrections.items():
        setattr(candidate, field, deepcopy(value))
        key = _correction_provenance_key(field)
        entry = correction_provenance(field, value)
        if entry is None:
            provenance.pop(key, None)
        else:
            provenance[key] = entry
    final = content_snapshot(candidate)
    if decision.result is None:
        removable = set()
    elif request.get("response_schema") in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA):
        resolve = v7_resolved_problem_codes if request["response_schema"] == TRANSCRIPTION_V7_SCHEMA else v6_resolved_problem_codes
        field_repairs = decision.corrections
        if only_figure_relations_changed(request.get("candidate") or {}, field_repairs):
            field_repairs = {key: value for key, value in field_repairs.items() if key != "figures"}
        removable = resolve(decision.result or {}, final, field_repairs,
                            bundle=request["bundle"], images=request["images"],
                            source_context=request.get("source_context"))
    elif request.get("response_schema") == TRANSCRIPTION_V5_SCHEMA:
        removable = v5_resolved_problem_codes(decision.result or {}, final, decision.corrections,
                                             bundle=request["bundle"], images=request["images"],
                                             source_context=request.get("source_context"))
    else:
        removable = resolved_problem_codes(decision.result or {}, final, decision.corrections)
    if decision.status != "passed":
        # 未通过的审核可以保存已确认的局部修正；只有重验真图后通过的审核可清除结构来源门禁。
        removable.discard("source_structure_conflict")
    elif reference_policy(request) and missing_page_evidence(request["bundle"][SOLUTION_FIGURE_FIELD]):
        removable.add(SOLUTION_FIGURE_REVIEW_REASON)
    previous = evidence.get("problems") or []
    if isinstance(previous, list):
        evidence["problems"] = [item for item in previous if _problem_code(item) not in removable]
        # approval_blockers 还会读取 evidence 中的 missing_stem，必须给它修后的证据。
        candidate.split_evidence = evidence
        if candidate.hard_gate_failed and previous and all(_problem_code(item) in removable for item in previous):
            candidate.hard_gate_failed = bool(approval_blockers(candidate))
    if set(decision.corrections) & {"stem_text", "options_json", "formulas", "figures"}:
        from app.services.questions.fingerprint import question_fingerprint

        # question_fingerprint 内部走统一的确定性规范化；备注不影响向量/同题身份。
        candidate.content_fingerprint = question_fingerprint(final)
        candidate.embedding_status = "stale"
        from app.services.questions.embeddings import mark_embedding_content_changed

        mark_embedding_content_changed(candidate)
        # 不提前 flush 修正字段：审核记录与内容必须共享一次 ORM version 增版。
        with db.no_autoflush:
            db.execute(delete(QuestionEmbedding).where(QuestionEmbedding.candidate_id == candidate.id))


def _save(
    db, run: _Run, claim: _Claim, request: dict | None, decision: Decision, attempts: list[dict],
    *, post_repair_verification: dict | None = None,
) -> bool:
    job, state = _lock_run(db, run)
    try:
        candidate = db.get(QuestionCandidate, claim.candidate_id, with_for_update=True, populate_existing=True)
    except StaleDataError as exc:
        raise _CandidateChanged from exc
    if (not _matches_claim(candidate, job, claim)
            or (run.recovery_operation_id and db.scalar(select(PaperQuestion.id).where(
                PaperQuestion.candidate_id == claim.candidate_id).limit(1)) is not None)):
        _mark_progress(state, claim.candidate_id, status="stale", reason="candidate_changed")
        _set_state(job, state)
        db.commit()
        return False
    entry = state["questions"][str(claim.candidate_id)]
    if entry.get("attempt_token") != run.token or entry.get("input_fingerprint") != claim.input_fingerprint:
        raise _superseded()
    if (request and reference_policy(request) and not is_adjudicate_policy(request)
            and not is_secondary_off(request)
            and (decision.status == "passed" or decision.corrections or _mapping(post_repair_verification).get("verified"))):
        try:
            decision = resolve_reference_review(
                request, decision, evidence=candidate.split_evidence, attempts=attempts,
                blockers=[*claim.blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])],
                source_bundle=job.stage_outputs["zjw_questions"]["questions"][claim.question_key]["bundle"],
                verification=_mapping(post_repair_verification), secondary_enabled=_secondary_binding(run, claim) is not None,
            )
        except (ReviewFailure, KeyError, TypeError, ValueError, AttributeError) as exc:
            if post_repair_verification is None:
                decision = failure_decision(ReviewFailure("ai_review_source_invalid", "解析来源凭证无效，请人工核对"))
            else:
                decision, post_repair_verification = _apply_verify_outcome(
                    decision, reasons=post_repair_verification["reasons"],
                    thinking_level=post_repair_verification.get("thinking_level"), verified=False, issues=[],
                    error_message=exc.message if isinstance(exc, ReviewFailure) else "二次审核或解析来源凭证无效",
                    failure_code=exc.code if isinstance(exc, ReviewFailure) else "ai_review_post_repair_verify_invalid",
                )
    elif (request and reference_policy(request) and (is_adjudicate_policy(request) or is_secondary_off(request))
            and (decision.status == "passed" or decision.corrections)):
        try:
            check_reference_source(
                request, candidate.split_evidence,
                job.stage_outputs["zjw_questions"]["questions"][claim.question_key]["bundle"],
                {**request["candidate"], **decision.corrections},
            )
        except (ReviewFailure, KeyError, TypeError, ValueError, AttributeError) as exc:
            if post_repair_verification is None:
                decision = failure_decision(ReviewFailure("ai_review_source_invalid", "解析来源凭证无效，请人工核对"))
            else:
                decision, post_repair_verification = _apply_verify_outcome(
                    decision, reasons=post_repair_verification["reasons"],
                    thinking_level=post_repair_verification.get("thinking_level"), verified=False, issues=[],
                    error_message=exc.message if isinstance(exc, ReviewFailure) else "二次审核或解析来源凭证无效",
                    failure_code=exc.code if isinstance(exc, ReviewFailure) else "ai_review_post_repair_verify_invalid",
                )
    if (request and not is_adjudicate_policy(request)
            and (decision.status == "passed" or decision.corrections)
            and (has_relations(claim.original.get("figures")) or has_relations(decision.corrections.get("figures")))):
        primary_attempt = getattr(claim, "primary_attempt", None)
        secondary = _secondary_binding(run, claim)
        primary = getattr(claim, "primary_binding", None) or run.binding
        if not _verified_exclusion_receipts(
            request, decision, evidence=candidate.split_evidence or {},
            blockers=[*claim.blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])],
            attempts=[primary_attempt, *attempts] if primary_attempt is not None else attempts,
            verification=_mapping(post_repair_verification),
            secondary_enabled=bool(secondary and secondary.get("binding_id") != primary.get("binding_id")),
        ):
            decision, post_repair_verification = _apply_verify_outcome(
                decision, reasons=verification_reasons(request, decision), thinking_level=None, verified=False, issues=[],
                error_message="重复图未获本题完整的初审和独立二审凭证", failure_code="ai_review_post_repair_verify_invalid",
            )
    # 仅审核模式不重跑向量：任何建议改动内容均保留供人工处理，不能修改候选正文。
    review_only = run.review_only or (bool(run.current_verify_ids) and claim.candidate_id not in run.current_verify_ids)
    if review_only and (decision.corrections or decision.additions
                            or _mapping(decision.result).get(SOLUTION_REGENERATION_KEY)):
        decision = replace(decision, status="needs_review", corrections={}, additions={},
                           issues=[*decision.issues, {"code": "ai_review_correction_requires_human",
                                   "message": "审核建议修改内容；仅审核恢复不改原始结果，请人工核对"}])
    # 新执行绝不把生成 additions 当成原文修正，也不应用历史 wire 的建议。
    if decision.additions:
        decision = failure_decision(ReviewFailure("ai_review_generation_forbidden", "图文审核不能自动生成答案或解析，请人工核对"))
    is_repair = bool(request is not None
                     and request.get("response_schema") in {TRANSCRIPTION_V4_SCHEMA, TRANSCRIPTION_V5_SCHEMA, TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA}
                     and _mapping(decision.result).get("schema_version") == request.get("response_schema"))
    preserved_exclusions = bool(
        request is not None
        and decision.corrections
        and _is_preserved_exclusion_case(request, decision, _mapping(post_repair_verification))
    )
    if decision.corrections and not (is_repair or preserved_exclusions):
        decision = failure_decision(ReviewFailure("ai_review_invalid_response", "旧版审核建议不能自动应用，请人工核对"))
    if decision.status == "passed" or decision.corrections or _mapping(decision.result).get(SOLUTION_REGENERATION_KEY):
        try:
            # 最后一道真实材料校验；确定修正即便仍需人工也必须再读全部真图。
            if request is None:
                raise ReviewFailure("ai_review_source_invalid", "审核来源请求缺失")
            recheck_materials(db, job, candidate, request)
        except (ReviewFailure, BusinessError, ImportStageError, ValueError, KeyError, TypeError, OSError):
            decision = failure_decision(ReviewFailure("ai_review_source_invalid", "审核来源材料无法重新核验，请人工核对"))
    evidence = deepcopy(_mapping(candidate.split_evidence))
    old_record = deepcopy(_mapping(evidence.get(_NAMESPACE)))
    provenance = _original_provenance(candidate, claim.original)
    stamp = _now().isoformat()
    if (is_repair or preserved_exclusions) and not review_only and decision.status in {"passed", "needs_review"}:
        _apply_transcription_corrections(db, candidate, evidence, provenance, decision, request=request)
        if is_repair and request["response_schema"] in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA):
            marker = _mapping(decision.result).get(SOLUTION_REGENERATION_KEY)
            if marker is None:
                provenance.pop(SOLUTION_REGENERATION_KEY, None)
            else:
                provenance[SOLUTION_REGENERATION_KEY] = deepcopy(marker)
    if (not review_only and decision.status == "passed" and request is not None
            and request.get("response_schema") == TRANSCRIPTION_SCHEMA
            and _mapping(decision.result).get("schema_version") == TRANSCRIPTION_SCHEMA):
        source = _mapping(_mapping(decision.result).get("source_content"))
        removable = {
            code for code, field in _EMPTY_PROBLEMS.items()
            if source.get(field.removesuffix("_text")) == "absent"
            and not str(getattr(candidate, field) or "").strip()
        }
        previous_problems = evidence.get("problems") or []
        if isinstance(previous_problems, list):
            evidence["problems"] = [item for item in previous_problems if _problem_code(item) not in removable]
            # 只撤销已被真图 absent 解释的旧空字段门禁，不动其他未知硬门禁。
            if (candidate.hard_gate_failed and previous_problems
                    and all(_problem_code(item) in removable for item in previous_problems)):
                candidate.hard_gate_failed = bool(approval_blockers(candidate))
    evidence.pop("system_approval", None)
    evidence["content_hash"] = content_hash_of(candidate)
    if request and request["source_context"].get("presentation_policy") == PDF_LINKS:
        provenance.pop("presentation", None)
        if decision.status == "passed" and (layout := resolve_presentation(candidate, request, decision.response)):
            provenance["presentation"] = layout
    evidence["content_provenance"] = provenance
    entry = state["questions"][str(claim.candidate_id)]
    executed_model = (
        public_model(claim.primary_binding)
        if getattr(claim, "primary_binding", None) is not None
        else public_model(request["model"])
        if isinstance(request, dict) and isinstance(request.get("model"), dict)
        else public_model(run.binding)
    )
    record = {
        "schema": SCHEMA, "status": decision.status, "issues": decision.issues, "checks": decision.checks,
        "bundle_hash": claim.bundle_hash, "input_content_hash": claim.content_hash,
        "content_hash": evidence["content_hash"], "model": executed_model, "reviewed_at": stamp,
        "candidate_id": str(candidate.id), "job_id": str(job.id),
        "candidate_version": claim.version, "result_version": int(candidate.version) + 1,
        "config_fingerprint": run.config_fingerprint, "source_fingerprint": claim.source_fingerprint,
        "input_fingerprint": claim.input_fingerprint, "attempt_token": run.token,
        "model_calls": entry.get("model_calls", 0), "logical_call_id": entry.get("logical_call_id"),
        "_original_content": claim.original,
        "_primary_content": old_record.get("_primary_content", old_record.get("_original_content", claim.original)),
        "_validated_response": decision.response,
        "_attempts": list({item["number"]: item for item in [*entry.get("_attempts", []), *attempts]}.values()),
        "_source_context": deepcopy(request["source_context"]) if request else source_context(job),
        "_input_provenance": deepcopy(request["content_provenance"]) if request else candidate_content_provenance(candidate),
        "_bundle": deepcopy(request["bundle"]) if request else None,
        "_image_manifest": image_manifest(request) if request else [],
    }
    if request is not None and request.get("response_schema") is not None:
        record["response_schema"] = request["response_schema"]
    if request and request.get("response_schema") == TRANSCRIPTION_V7_SCHEMA:
        record["_whole_text_actions"] = True
        record["_formula_index_guard"] = True
    if decision.result is not None:
        record["result"] = deepcopy(decision.result)
    operations = _mapping(decision.response).get("figure_exclusions")
    if (request and operations and not review_only and (is_repair or preserved_exclusions)
            and decision.status in {"passed", "needs_review"} and has_relations(decision.corrections.get("figures"))):
        # 与正文同一事务记下实际变化。初审提议、二审通过或已有关系均不能代替应用凭证。
        from app.services.imports.ai_review_display import applied_exclusions

        exclusions = applied_exclusions(request, decision.corrections["figures"], operations)
        if exclusions:
            record["_applied_figure_exclusions"] = exclusions
    if post_repair_verification is not None:
        record["post_repair_verification"] = deepcopy(post_repair_verification)
        secondary = _secondary_binding(run, claim)
        if secondary:
            record["post_repair_verification"]["model_name"] = secondary["model_name"]
    if getattr(claim, "primary_attempt", None) is not None:
        record["_primary_operation_id"] = old_record.get("_primary_operation_id", old_record.get("_recovery_operation_id"))
        # 回执沿用原调用编号，独立标记，不能计入本次调用或覆盖同号的二审。
        record["_attempts"].insert(0, {**claim.primary_attempt, "reused": True})
    if _recovery_target(run, claim.candidate_id):
        record["_recovery_operation_id"] = run.recovery_operation_id
        record["_effective_request_parameters"] = deepcopy(run.recovery_parameters)
    if (request and post_repair_verification and post_repair_verification.get("verified")
            and (pdf_consistency(request) or is_adjudicate_policy(request)
                 or "figure_exclusions" in post_repair_verification.get("reasons", []))
            and _secondary_binding(run, claim)):
        record["_secondary_receipt"] = secondary_receipt(record, _secondary_binding(run, claim))
    if old_record:
        history = old_record.pop("_history", [])
        record["_history"] = [*(history if isinstance(history, list) else []), old_record]
    evidence[_NAMESPACE] = record
    candidate.split_evidence = evidence
    if decision.status != "passed":
        candidate.status = CandidateStatus.review_required
    blocking_error = _candidate_blocking_error(decision, post_repair_verification)
    _mark_progress(state, candidate.id, status=decision.status, blocking_error=blocking_error)
    state["questions"][str(candidate.id)].update(result_content_hash=evidence["content_hash"], result_version=record["result_version"])
    _set_state(job, state)
    db.commit()
    return blocking_error is not None


_RETRY_FEEDBACK_PREFIX = (
    "上一轮 JSON 返回未通过严格契约校验，请基于原图与原始数据直接重新输出完整合法 JSON，务必修正以下问题："
)
_RETRY_FEEDBACK_MAX_CHARS = 400


def _with_retry_feedback(request: dict, retry_feedback: str | None) -> dict:
    """按冻结的 max_input_chars 剩余预算附加纠错反馈；空间不足时缩减或省略，绝不越界。"""
    if not retry_feedback or not isinstance(request.get("messages"), list):
        return request
    max_chars = request.get("_max_input_chars")
    used_chars = request.get("_prompt_char_count")
    allowed_detail = _RETRY_FEEDBACK_MAX_CHARS
    if isinstance(max_chars, int) and isinstance(used_chars, int):
        remaining = max_chars - used_chars - len(_RETRY_FEEDBACK_PREFIX)
        if remaining < 8:
            return request
        allowed_detail = min(allowed_detail, remaining)
    note = _RETRY_FEEDBACK_PREFIX + retry_feedback[:allowed_detail]
    return {
        **request,
        "messages": [*request["messages"], {"role": "user", "content": note}],
    }


# 只有通过当前题身份与全图覆盖的完整响应可进入纠错；R1、T9 不能从残片证明这些前提。
_CORRECTION_HINTS: dict[str, str] = {
    ReviewReason.SCHEMA: (
        "请按示例核实字段名、类型、枚举、证据和长度；删除顶层 issues、figures、asset_decisions 等未声明键；"
        "fields 的字符串只能是 match 或 absent，有差异在该字段内给修正对象或 problem 对象。"
    ),
    ReviewReason.TEXT_ACTION: ZJW_TEXT_ACTIONS,
    ReviewReason.FIELD_STATE: (
        "核对 observation_limits；候选为空不代表原图没有，确实均无才用 absent，"
        "原图有且候选完整才用 match。若备注混入解析，分别提供完整备注和移除重复后的完整解析及证据。"
        "以图为准，不能看清用 problem。公式确认只限可核对集合，不得照抄。"
        "非空 formulas 是核对索引，内嵌正文不算重复，一致填 match，不得填 absent 或清空。"
    ),
    ReviewReason.FORMULA: "逐图核对，仅确认可核对集合中确属纯公式且正文已转写的 ID；不是纯公式或看不清用 problem。",
    ReviewReason.LATEX: "请核对修正值中的公式定界符和转义，不改变原文。" + JSON_ESCAPE_DIAGNOSTIC,
}


def _correction_hint(attempt: dict) -> str | None:
    reason = attempt.get("reason")
    hint = _CORRECTION_HINTS.get(reason) if isinstance(reason, str) else None
    if not hint:
        return None
    from app.services.imports.ai_review_transcription_v7 import Observations
    names = attempt.get("fields", [])
    if not isinstance(names, list) or any(
        not isinstance(field, str) or (field not in Observations.model_fields and field != "confirmed_formula_figure_ids")
        for field in names
    ):
        return None
    return f"{', '.join(names)}：{hint}" if names else hint


def _retry_plan(run, claim, request, model, error, attempt, feedback, thinking):
    """串行与并发共用，历史快照保留升档；新策略一次纠错，未知回执在预算内有界重发。"""
    if error.upstream_unavailable:
        attempt["upstream_unavailable"] = True
    number = attempt["number"]
    remaining = number < _effective_parameters(run, claim.candidate_id)["max_attempts"]
    if request.get("zjw_review_policy") != ZJW_REVIEW_POLICY:
        retry = remaining and error.code in _RETRYABLE_FAILURES
        if pdf_consistency(request):
            # 读取超时、上游断流或网关 5xx 都可能已经计费；只有确定的回执或未受理才能补发。
            attempt["retry_action"] = "stop"
            if error.code == "ai_review_invalid_response" and attempt.get("raw_result") is not None:
                retry = retry and bool(error.diagnostic) and _with_retry_feedback(request, error.diagnostic) is not request
                if retry:
                    attempt["retry_action"] = "correct"
            elif error.reason in (ReviewReason.NOT_SENT, ReviewReason.POOL, ReviewReason.RATE):
                retry = retry and (error.retry_after_seconds or 0) <= 30
                if retry:
                    attempt.update(retry_action="backoff", transport=error.reason.value, retry_delay_seconds=max(
                        _retry_delay(run, claim, error.code), compute_backoff_seconds(error, number - 1),
                    ))
            else:
                retry = False
        if retry and error.code == "ai_review_invalid_response":
            levels = dynamic_thinking_levels(request, run.binding, model)
            if levels is not None:
                return True, error.diagnostic, escalated_thinking_level(thinking, levels) or thinking
            return True, error.diagnostic, _next_thinking_level(run, model, thinking) or thinking
        return retry, None, thinking
    reason = error.reason or {
        "ai_review_image_coverage": ReviewReason.COVERAGE, "ai_review_identity_mismatch": ReviewReason.IDENTITY,
    }.get(error.code, ReviewReason.UNKNOWN)
    attempt.update(reason=reason.value, retry_action="stop")
    if error.fields:
        attempt["fields"] = list(error.fields)
    if remaining and not feedback:
        if hint := _correction_hint(attempt):
            # 放不下完整诊断时不花费一轮重复请求。
            revised = _with_retry_feedback(request, hint)
            if revised is not request and revised["messages"][-1]["content"].endswith(hint):
                attempt.update(retry_action="correct")
                return True, hint, None
        elif number <= 2 and reason in (
            ReviewReason.NOT_SENT, ReviewReason.POOL, ReviewReason.RATE, ReviewReason.UNKNOWN_RECEIPT,
        ):
            if (error.retry_after_seconds or 0) <= 30:
                delay = max(_retry_delay(run, claim, error.code), compute_backoff_seconds(error, number - 1))
                attempt.update(retry_action="backoff", retry_delay_seconds=delay)
                return True, None, None
    return False, None, None


def _verify_retry_plan(
    run: _Run, claim: _Claim, err: ReviewFailure, attempt: dict, verify_attempts: int,
    *, live: bool = True, verify_request: dict | None = None, has_feedback: bool = False,
) -> tuple[bool, float]:
    """二审瞬时技术故障退避重发；增强二审（adjudicate-v1）额外允许 1 次格式/LaTeX 纠错重试。"""
    if err.upstream_unavailable:
        attempt["upstream_unavailable"] = True
    binding = _secondary_binding(run, claim)
    params = binding["request_parameters"] if binding else {}
    max_attempts = int(params.get("max_attempts", 1))
    if (verify_request is not None
            and verify_request.get("adjudication_mode") == SECONDARY_REVIEW_POLICY_ADJUDICATE
            and err.code == "ai_review_invalid_response"
            and attempt.get("raw_result") is not None
            and err.diagnostic
            and not has_feedback
            and verify_attempts < max_attempts
            and _with_retry_feedback(verify_request, err.diagnostic) is not verify_request):
        attempt["retry_action"] = "correct"
        return True, 0.0
    retryable_reason = err.reason in (None, ReviewReason.NOT_SENT, ReviewReason.POOL, ReviewReason.RATE, ReviewReason.UNKNOWN_RECEIPT)
    if getattr(run, "pdf_guarded", False):
        retryable_reason = err.reason in (ReviewReason.NOT_SENT, ReviewReason.POOL, ReviewReason.RATE)
    if (err.code in {"ai_review_timeout", "ai_review_call_failed"}
            and retryable_reason and verify_attempts < max_attempts
            and (err.retry_after_seconds or 0) <= 30):
        configured = float(params.get("retry_delay_seconds", 0))
        backoff_reasons = (
            (ReviewReason.NOT_SENT, ReviewReason.POOL, ReviewReason.RATE, ReviewReason.UNKNOWN_RECEIPT)
            if live else (ReviewReason.NOT_SENT, ReviewReason.POOL, ReviewReason.RATE)
        )
        backoff = compute_backoff_seconds(err, max(0, verify_attempts - 1)) if err.reason in backoff_reasons else 0.0
        delay = max(configured, backoff)
        attempt.update(retry_action="backoff", retry_delay_seconds=delay)
        return True, delay
    attempt["retry_action"] = "stop"
    return False, 0.0


def _evaluate_primary_receipt(claim: _Claim, request: dict) -> Decision:
    assert claim.primary_attempt is not None
    blockers = [*claim.blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])]
    decision = evaluate_response(claim.primary_attempt["raw_result"], request, blockers=blockers)
    validate_repair_corrections(decision.corrections)
    return decision
def _run_candidate(db, run: _Run, claim: _Claim, reviewer, *, post_repair_verifier=None) -> bool:
    request, attempts, post_repair_verification = None, [], None
    try:
        try:
            request, model = _prepare(db, run, claim, injected=reviewer is not None)
        except (BusinessError, ImportStageError, ValueError, KeyError, TypeError, OSError) as exc:
            if isinstance(exc, ImportStageSuperseded):
                raise
            raise ReviewFailure("ai_review_source_invalid", "审核来源图片或输入无法完整核验") from exc
        if request.get("manual_content_required") is True:
            decision = replace(failure_decision(ReviewFailure(
                "ai_review_manual_content_required", request["manual_content_message"],
            )), status="needs_review")
            return bool(_save(db, run, claim, request, decision, []))
        if getattr(claim, "primary_attempt", None) is not None:
            decision = _evaluate_primary_receipt(claim, request)
        else:
            retry_feedback: str | None = getattr(claim, "retry_feedback", None)
            thinking_override: str | None = None
            while True:
                number, logical_id = _reserve(db, run, claim)
                attempt = {"number": number, "status": "failed"}
                if number == 1:
                    thinking_override = initial_thinking_level(
                        request, run.binding, model, blockers=claim.blockers, number=number,
                    )
                if thinking_override is not None:
                    attempt["thinking_level"] = thinking_override
                if reviewer is None:
                    attempt["response_format"] = _review_transport(run, model, request)
                error = None
                attempt_request = _with_retry_feedback(request, retry_feedback)
                try:
                    # 领取/输入读取/计费预留事务均已提交。网络及离线钩子拿不到 ORM/Session。
                    raw = (
                        reviewer(deepcopy(attempt_request))
                        if reviewer is not None
                        else _network_review(
                            run, model, attempt_request, logical_id,
                            thinking_level_override=thinking_override,
                        )
                    )
                    attempt["raw_result"] = sanitize_jsonb_payload(private_raw_result(raw))
                    blockers = [*claim.blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])]
                    decision = evaluate_response(raw, request, blockers=blockers, live=reviewer is None)
                    validate_repair_corrections(decision.corrections)
                except (SQLAlchemyError, ImportStageSuperseded):
                    raise
                except ReviewFailure as exc:
                    error = exc
                except Exception as exc:
                    error = _call_failure(exc)
                if error is None:
                    attempt["status"] = "received"
                    attempts.append(attempt)
                    _note_attempt(db, run, claim, attempt, retry=False)
                    break
                attempt["code"] = error.code
                if attempt.get("response_format") == "json_schema":
                    attempt["failure_message"] = error.message
                attempts.append(attempt)
                retry, retry_feedback, thinking_override = _retry_plan(
                    run, claim, request, model, error, attempt, retry_feedback, thinking_override,
                )
                _note_attempt(db, run, claim, attempt, retry=retry)
                if not retry:
                    raise error
        if decision.status in {"passed", "needs_review"}:
            reasons = verification_reasons(request, decision)
            if reasons:
                verify_recorded = None
                try:
                    verify_request, verify_model, verify_recorded = _prepare_secondary_review(
                        db, run, claim, request, decision, reasons, injected=post_repair_verifier is not None,
                    )
                    if reviewer is not None and post_repair_verifier is None:
                        raise ReviewFailure("secondary_review_unavailable", "未提供离线二次审核器")
                    verify_attempts = 0
                    verify_feedback: str | None = None
                    all_blockers = [*claim.blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])]
                    while True:
                        v_number, v_logical_id = _reserve(db, run, claim, secondary=True)
                        verify_attempts += 1
                        v_attempt = {"number": v_number, "status": "failed", "phase": "verify"}
                        if post_repair_verifier is None:
                            v_attempt["response_format"] = _review_transport(run, verify_model, verify_request)
                        v_attempt_request = _with_retry_feedback(verify_request, verify_feedback)
                        try:
                            v_raw = (
                                post_repair_verifier(deepcopy(v_attempt_request))
                                if post_repair_verifier is not None
                                else _network_review(run, verify_model, v_attempt_request, v_logical_id)
                            )
                            v_attempt["raw_result"] = sanitize_jsonb_payload(private_raw_result(v_raw))
                            decision, post_repair_verification = _evaluate_secondary_response(
                                request, decision, verify_request, v_raw,
                                blockers=all_blockers, reasons=reasons,
                                thinking_level=verify_recorded, live=post_repair_verifier is None,
                            )
                            v_attempt["status"] = "received"
                            attempts.append(v_attempt)
                            _note_attempt(db, run, claim, v_attempt, retry=False)
                            break
                        except (SQLAlchemyError, ImportStageSuperseded, _CandidateChanged):
                            raise
                        except Exception as exc:
                            err = exc if isinstance(exc, ReviewFailure) else _call_failure(exc)
                            v_attempt["code"] = err.code
                            retry, _ = _verify_retry_plan(
                                run, claim, err, v_attempt, verify_attempts,
                                live=post_repair_verifier is None,
                                verify_request=verify_request,
                                has_feedback=verify_feedback is not None,
                            )
                            if retry and v_attempt.get("retry_action") == "correct":
                                verify_feedback = err.diagnostic
                            attempts.append(v_attempt)
                            _note_attempt(db, run, claim, v_attempt, retry=retry)
                            if retry:
                                continue
                            decision, post_repair_verification = _apply_verify_outcome(
                                decision, reasons=reasons, thinking_level=verify_recorded,
                                verified=False, issues=[], error_message=err.message, failure_code=err.code,
                            )
                            break
                except ReviewFailure as exc:
                    db.rollback()
                    decision, post_repair_verification = _apply_verify_outcome(
                        decision, reasons=reasons, thinking_level=verify_recorded,
                        verified=False, issues=[], error_message=exc.message,
                        failure_code=exc.code,
                        skip_reason=exc.code if exc.code.startswith("secondary_review_") else None,
                    )
    except _CandidateChanged:
        _mark_changed(db, run, claim)
        return False
    except ReviewFailure as exc:
        db.rollback()
        decision = failure_decision(exc)
    try:
        return bool(_save(db, run, claim, request, decision, attempts, post_repair_verification=post_repair_verification))
    except _CandidateChanged:
        _mark_changed(db, run, claim)
        return False


def _format_stage_failure_message(
    db,
    run: _Run,
    failed_items: list[tuple[uuid.UUID, dict]],
) -> tuple[str, str, str, bool]:
    first_cid, first_entry = failed_items[0]
    err_info = _mapping(first_entry.get("error"))
    phase = str(err_info.get("phase") or "primary_review")
    reason_code = str(err_info.get("code") or "ai_review_call_failed")
    raw_msg = str(err_info.get("message") or "独立审核调用异常").strip().rstrip("。；;")
    retryable = all(
        _mapping(entry.get("error")).get("retryable", True) is not False
        for _, entry in failed_items
    )
    order = db.scalar(
        select(QuestionCandidate.source_order).where(QuestionCandidate.id == first_cid)
    )
    phase_label = "独立二审" if phase == "secondary_review" else "独立 AI 审核"
    order_text = f"第 {order} 题" if isinstance(order, int) and order > 0 else "候选题"
    target_text = f"{order_text}等 {len(failed_items)} 题" if len(failed_items) > 1 else order_text
    message = (
        f"{phase_label}报错（{target_text}）：{raw_msg}。"
        "流程已暂停并保留已完成审核进度，请排查或待服务恢复后重试失败阶段。"
    )
    return message, reason_code, phase, retryable


# 失败题数不超过总数一半时，只把失败题留给人工，任务整体继续；超过一半说明模型服务或来源出了系统性问题，
# 仍整任务失败并保持可观察，避免把整卷服务中断悄悄变成一整卷待人工。
ISOLATED_FAILURE_MAX_RATIO = 0.5


def _isolate_minor_failures(run: _Run, questions: dict, failed_items: list, now_iso: str) -> list[dict]:
    """把少数题的审核失败降级为待人工，保留错误供重审使用；不重发任何请求。

    只作用于普通流水线运行：恢复与重审运行仍按原语义失败，调用方才能看到本次重试的真实结果。
    返回被隔离题的 {candidate_id, code}，空列表表示不隔离。
    """
    if not failed_items or run.recovery_operation_id is not None:
        return []
    if len(failed_items) > len(run.candidate_ids) * ISOLATED_FAILURE_MAX_RATIO:
        return []
    isolated = []
    for candidate_id, entry in failed_items:
        questions[str(candidate_id)] = {**entry, "status": "needs_review", "isolated_failure": True, "finished_at": now_iso}
        isolated.append({"candidate_id": str(candidate_id), "code": _mapping(entry.get("error")).get("code")})
    return isolated


def _finish(db, run: _Run) -> None:
    job, state = _lock_run(db, run)
    questions = _mapping(state.get("questions"))
    for candidate_id in run.candidate_ids:
        q_entry = _mapping(questions.get(str(candidate_id)))
        if q_entry.get("attempt_token") == run.token and q_entry.get("status") == "running":
            raise _superseded()
    failed_items = [
        (candidate_id, _mapping(questions.get(str(candidate_id))))
        for candidate_id in run.candidate_ids
        if _mapping(questions.get(str(candidate_id))).get("status") == "failed"
    ]
    now = _now()
    now_iso = now.isoformat()
    isolated = _isolate_minor_failures(run, questions, failed_items, now_iso)
    if isolated:
        state["questions"] = questions
        state["isolated_failed_count"] = len(isolated)
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, action="import.ai_review_failure_isolated",
            actor_role="system", import_job_id=job.id, paper_id=job.paper_id,
            evidence={"count": len(isolated), "question_count": len(run.candidate_ids), "failures": isolated},
        ))
        failed_items = []
    if failed_items:
        completed_statuses = [
            _mapping(questions.get(str(candidate_id))).get("status")
            for candidate_id in run.candidate_ids
            if _mapping(questions.get(str(candidate_id))).get("status") in {"passed", "needs_review", "stale"}
        ]
        stage_message, reason_code, phase, retryable = _format_stage_failure_message(db, run, failed_items)
        # 上游限流或账号故障换一份试卷也会失败，单独报错码让批量导入暂停。
        error_code = (
            MODEL_UPSTREAM_UNAVAILABLE
            if any((entry.get("_attempts") or [{}])[-1].get("upstream_unavailable") for _, entry in failed_items)
            else "AI_REVIEW_FAILED"
        )
        error_payload = {
            "code": error_code,
            "reason_code": reason_code,
            "phase": phase,
            "message": stage_message,
            "retryable": retryable,
        }
        state.update(
            status="failed",
            finished_at=now_iso,
            attempt_owner=None,
            attempt_executor=None,
            attempt_expires_at=None,
            finished_count=len(completed_statuses),
            passed_count=completed_statuses.count("passed"),
            failed_count=len(failed_items),
            needs_review_count=completed_statuses.count("needs_review"),
            stale_count=completed_statuses.count("stale"),
            error=error_payload,
        )
        _set_state(job, state)
        if run.recovery_operation_id is not None:
            recovery = _recovery_state(job)
            recovery.update(
                status="failed",
                finished_at=now_iso,
                attempt_token=run.token,
                error=error_payload,
                results={
                    str(candidate_id): {
                        key: value
                        for key, value in _mapping(questions.get(str(candidate_id))).items()
                        if key in {
                            "status", "model_calls", "secondary_review_calls", "logical_call_id",
                            "input_fingerprint", "result_content_hash", "result_version",
                            "_recovery_operation_id", "reason", "error",
                        }
                    }
                    for candidate_id in run.recovery_candidate_ids
                },
            )
            if run.review_only:
                original = recovery["original_job"]
                job.status = ImportJobStatus(original["status"])
                job.current_stage = ImportJobStage(original["current_stage"])
                job.progress = Decimal(original["progress"]) if original["progress"] is not None else None
                job.finished_at = datetime.fromisoformat(original["finished_at"]) if original["finished_at"] else None
                job.error_code = original["error_code"]
                job.error_detail = deepcopy(original["error_detail"])
                job.celery_task_id = original["celery_task_id"]
                recovery["pipeline_finished_at"] = now_iso
                _set_recovery_state(job, recovery)
                db.add(AuditEvent(
                    entity_type="import_job", entity_id=job.id,
                    action="import.ai_review_current_model_recovery_stopped", actor_role="system",
                    import_job_id=job.id, paper_id=job.paper_id, reason=reason_code,
                    evidence={"operation_id": run.recovery_operation_id, "error": error_payload},
                ))
                db.commit()
                return
            _set_recovery_state(job, recovery)
        job.status = ImportJobStatus.failed
        job.current_stage = ImportJobStage.embedding
        job.finished_at = now
        job.error_code = error_code
        job.error_detail = {
            "message": stage_message,
            "retryable": retryable,
            "reason_code": reason_code,
            "phase": phase,
        }
        db.add(AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.ai_review_failed",
            actor_role="system",
            import_job_id=job.id,
            paper_id=job.paper_id,
            reason=reason_code,
            evidence={
                "error_code": error_code,
                "reason_code": reason_code,
                "phase": phase,
                "retryable": retryable,
                "finished_count": len(completed_statuses),
                "failed_count": len(failed_items),
                "question_count": len(run.candidate_ids),
            },
        ))
        db.commit()
        return
    statuses = [_mapping(questions.get(str(candidate_id))).get("status") for candidate_id in run.candidate_ids]
    if any(status not in {"passed", "needs_review", "stale"} for status in statuses):
        raise _superseded()
    state.update(
        status="succeeded", finished_at=now_iso,
        attempt_owner=None, attempt_executor=None, attempt_expires_at=None, error=None,
        finished_count=len(statuses), passed_count=statuses.count("passed"), failed_count=0,
        needs_review_count=statuses.count("needs_review"), stale_count=statuses.count("stale"),
    )
    _set_state(job, state)
    if run.recovery_operation_id is not None:
        recovery = _recovery_state(job)
        recovery.update(status="succeeded", finished_at=state["finished_at"], attempt_token=run.token,
                        results={str(candidate_id): {
                            key: value for key, value in _mapping(_mapping(state.get("questions")).get(str(candidate_id))).items()
                            if key in {"status", "model_calls", "secondary_review_calls", "logical_call_id", "input_fingerprint", "result_content_hash",
                                       "result_version", "_recovery_operation_id", "reason"}
                        } for candidate_id in run.recovery_candidate_ids})
        if run.review_only:
            original = recovery["original_job"]
            job.status = ImportJobStatus(original["status"])
            job.current_stage = ImportJobStage(original["current_stage"])
            job.progress = Decimal(original["progress"]) if original["progress"] is not None else None
            job.finished_at = datetime.fromisoformat(original["finished_at"]) if original["finished_at"] else None
            job.error_code = original["error_code"]
            job.error_detail = deepcopy(original["error_detail"])
            job.celery_task_id = original["celery_task_id"]
            recovery["pipeline_finished_at"] = state["finished_at"]
            db.add(AuditEvent(entity_type="import_job", entity_id=job.id,
                              action="import.ai_review_current_model_recovery_finished", actor_role="system",
                              import_job_id=job.id, paper_id=job.paper_id,
                              evidence={"operation_id": run.recovery_operation_id, "results": recovery["results"]}))
        _set_recovery_state(job, recovery)
    db.commit()


def _close_executor(fd: int) -> None:
    try:
        # Never LOCK_UN: another forked executor may still own the shared fd.
        os.close(fd)
    except BaseException:
        # Resource cleanup must not replace an exception already leaving the run.
        logger.warning("AI review executor credential could not be closed")


def _rollback_quietly(db) -> None:
    try:
        db.rollback()
    except BaseException:
        # The original exception remains visible; the closed executor credential
        # permits reconciliation even when the database cannot currently be used.
        logger.warning("AI review rollback unavailable; preserving the original error")


def _cleanup_run(db, run: _Run, exc_type, exc_value, traceback) -> bool:
    if exc_type is None:
        return False
    try:
        db.rollback()
        job, _ = _lock_run(db, run)
        if release_ai_review_attempt(job, run.owner, run.token, run.executor):
            db.commit()
        else:
            db.rollback()
    except ImportStageSuperseded:
        # Cancellation, recrop, a new token or a terminal job belongs to its new
        # owner. In particular, never resurrect or rewrite a human decision.
        _rollback_quietly(db)
    except BaseException:
        _rollback_quietly(db)
        logger.warning("AI review lease cleanup unavailable; executor recovery remains deferred")
    return False


def _ai_review_max_concurrency(db=None) -> int:
    return get_ai_concurrency(db).review_concurrency


@dataclass
class _InFlightCandidate:
    """主线程维护的单题状态：PyMuPDF 与数据库读写始终留在主线程，仅网络调用入线程池。"""

    claim: _Claim
    request: dict
    model: object
    attempts: list[dict]
    retry_feedback: str | None = None
    thinking_override: str | None = None
    not_before: float = 0.0
    attempt_number: int = 0
    phase: str = "review"
    pending_decision: Decision | None = None
    verify_request: dict | None = None
    verify_model: object = None
    verify_attempts: int = 0
    verify_feedback: str | None = None
    verify_reasons: list[str] = dataclass_field(default_factory=list)
    verify_thinking_level: str | None = None
    post_repair_verification: dict | None = None
    last_error: ReviewFailure | None = None


def _run_candidates_concurrently(db, run: _Run, *, concurrency: int) -> None:
    """主线程串行执行数据库与 PyMuPDF 准备/复核，线程池仅并发执行纯 HTTP 模型调用。"""
    pending_ids = list(run.candidate_ids)
    retry_queue: list[_InFlightCandidate] = []
    in_flight: dict[Future, _InFlightCandidate] = {}

    def save_or_mark_changed(item: _InFlightCandidate, decision: Decision) -> None:
        try:
            _save(
                db, run, item.claim, item.request, decision, item.attempts,
                post_repair_verification=item.post_repair_verification,
            )
        except _CandidateChanged:
            _mark_changed(db, run, item.claim)

    def dispatch_attempt(pool: ThreadPoolExecutor, item: _InFlightCandidate) -> None:
        try:
            number, logical_id = _reserve(db, run, item.claim)
        except _CandidateChanged:
            _mark_changed(db, run, item.claim)
            return
        except ReviewFailure as exc:
            db.rollback()
            save_or_mark_changed(item, failure_decision(exc))
            return
        item.attempt_number = number
        if number == 1:
            item.thinking_override = initial_thinking_level(
                item.request, run.binding, item.model, blockers=item.claim.blockers, number=number,
            )
        attempt_request = _with_retry_feedback(item.request, item.retry_feedback)
        ctx = contextvars.copy_context()
        if item.thinking_override is not None:
            future = pool.submit(
                ctx.run, _network_review, run, item.model, attempt_request, logical_id,
                thinking_level_override=item.thinking_override,
            )
        else:
            future = pool.submit(ctx.run, _network_review, run, item.model, attempt_request, logical_id)
        in_flight[future] = item

    def dispatch_verify(pool: ThreadPoolExecutor, item: _InFlightCandidate, verify_model) -> None:
        assert item.verify_request is not None and item.pending_decision is not None
        try:
            number, logical_id = _reserve(db, run, item.claim, secondary=True)
        except _CandidateChanged:
            _mark_changed(db, run, item.claim)
            return
        except ReviewFailure as exc:
            db.rollback()
            final_decision, meta = _apply_verify_outcome(
                item.pending_decision, reasons=item.verify_reasons,
                thinking_level=item.verify_thinking_level, verified=False, issues=[],
                error_message=exc.message, failure_code=exc.code,
            )
            item.post_repair_verification = meta
            save_or_mark_changed(item, final_decision)
            return
        item.attempt_number = number
        item.verify_attempts += 1
        v_attempt_request = _with_retry_feedback(item.verify_request, item.verify_feedback)
        ctx = contextvars.copy_context()
        future = pool.submit(ctx.run, _network_review, run, verify_model, v_attempt_request, logical_id)
        in_flight[future] = item

    def start_next_candidate(pool: ThreadPoolExecutor, candidate_id: uuid.UUID) -> None:
        claim = _claim_candidate(db, run, candidate_id)
        if claim is None:
            return
        try:
            try:
                request, model = _prepare(db, run, claim, injected=False)
            except (BusinessError, ImportStageError, ValueError, KeyError, TypeError, OSError) as exc:
                if isinstance(exc, ImportStageSuperseded):
                    raise
                raise ReviewFailure("ai_review_source_invalid", "审核来源图片或输入无法完整核验") from exc
        except _CandidateChanged:
            _mark_changed(db, run, claim)
            return
        except ReviewFailure as exc:
            db.rollback()
            try:
                _save(db, run, claim, None, failure_decision(exc), [])
            except _CandidateChanged:
                _mark_changed(db, run, claim)
            return
        if request.get("manual_content_required") is True:
            decision = replace(failure_decision(ReviewFailure(
                "ai_review_manual_content_required", request["manual_content_message"],
            )), status="needs_review")
            try:
                _save(db, run, claim, request, decision, [])
            except _CandidateChanged:
                _mark_changed(db, run, claim)
            return
        if getattr(claim, "primary_attempt", None) is not None:
            item = _InFlightCandidate(claim=claim, request=request, model=model, attempts=[])
            try:
                decision = _evaluate_primary_receipt(claim, request)
            except ReviewFailure as exc:
                db.rollback()
                save_or_mark_changed(item, failure_decision(exc))
                return
            reasons = verification_reasons(request, decision) if decision.status in {"passed", "needs_review"} else []
            if reasons:
                try:
                    verify_request, verify_model, verify_recorded = _prepare_secondary_review(
                        db, run, claim, request, decision, reasons,
                    )
                except ReviewFailure as exc:
                    db.rollback()
                    final_decision, meta = _apply_verify_outcome(
                        decision, reasons=reasons, thinking_level=None,
                        verified=False, issues=[], error_message=exc.message, failure_code=exc.code,
                        skip_reason=exc.code if exc.code.startswith("secondary_review_") else None,
                    )
                    item.post_repair_verification = meta
                    save_or_mark_changed(item, final_decision)
                    return
                item.phase = "verify"
                item.pending_decision = decision
                item.verify_reasons = reasons
                item.verify_thinking_level = verify_recorded
                item.verify_request = verify_request
                item.verify_model = verify_model
                dispatch_verify(pool, item, verify_model)
                return
            save_or_mark_changed(item, decision)
            return
        dispatch_attempt(pool, _InFlightCandidate(claim=claim, request=request, model=model, attempts=[],
                                                 retry_feedback=getattr(claim, "retry_feedback", None)))

    def handle_completed(pool: ThreadPoolExecutor, item: _InFlightCandidate, future: Future) -> None:
        if item.phase == "verify":
            assert item.pending_decision is not None and item.verify_request is not None
            v_attempt = {
                "number": item.attempt_number, "status": "failed", "phase": "verify",
                "response_format": _review_transport(run, item.verify_model, item.verify_request),
            }
            all_blockers = [
                *item.claim.blockers,
                *(_problem_code(p) for p in item.request["bundle"].get("problems") or []),
            ]
            try:
                v_raw = future.result()
                v_attempt["raw_result"] = sanitize_jsonb_payload(private_raw_result(v_raw))
                final_decision, meta = _evaluate_secondary_response(
                    item.request, item.pending_decision, item.verify_request, v_raw,
                    blockers=all_blockers, reasons=item.verify_reasons,
                    thinking_level=item.verify_thinking_level, live=True,
                )
                v_attempt["status"] = "received"
                item.attempts.append(v_attempt)
                _note_attempt(db, run, item.claim, v_attempt, retry=False)
            except _CandidateChanged:
                _mark_changed(db, run, item.claim)
                return
            except (SQLAlchemyError, ImportStageSuperseded):
                raise
            except Exception as exc:
                err = exc if isinstance(exc, ReviewFailure) else _call_failure(exc)
                item.last_error = err
                v_attempt["code"] = err.code
                retry, delay = _verify_retry_plan(
                    run, item.claim, err, v_attempt, item.verify_attempts,
                    verify_request=item.verify_request,
                    has_feedback=item.verify_feedback is not None,
                )
                if retry and v_attempt.get("retry_action") == "correct":
                    item.verify_feedback = err.diagnostic
                item.attempts.append(v_attempt)
                try:
                    _note_attempt(db, run, item.claim, v_attempt, retry=retry)
                except _CandidateChanged:
                    _mark_changed(db, run, item.claim)
                    return
                if retry:
                    item.not_before = time.monotonic() + delay
                    retry_queue.append(item)
                    return
                final_decision, meta = _apply_verify_outcome(
                    item.pending_decision, reasons=item.verify_reasons,
                    thinking_level=item.verify_thinking_level, verified=False, issues=[],
                    error_message=err.message, failure_code=err.code,
                )
            item.post_repair_verification = meta
            save_or_mark_changed(item, final_decision)
            return
        attempt = {"number": item.attempt_number, "status": "failed",
                   "response_format": _review_transport(run, item.model, item.request)}
        if item.thinking_override is not None:
            attempt["thinking_level"] = item.thinking_override
        error: ReviewFailure | None = None
        decision: Decision | None = None
        try:
            raw = future.result()
            attempt["raw_result"] = sanitize_jsonb_payload(private_raw_result(raw))
            blockers = [
                *item.claim.blockers,
                *(_problem_code(p) for p in item.request["bundle"].get("problems") or []),
            ]
            decision = evaluate_response(raw, item.request, blockers=blockers, live=True)
            validate_repair_corrections(decision.corrections)
        except (SQLAlchemyError, ImportStageSuperseded):
            raise
        except ReviewFailure as exc:
            error = exc
        except Exception as exc:
            error = _call_failure(exc)
        if error is None and decision is not None:
            attempt["status"] = "received"
            item.attempts.append(attempt)
            try:
                _note_attempt(db, run, item.claim, attempt, retry=False)
            except _CandidateChanged:
                _mark_changed(db, run, item.claim)
                return
            if decision.status in {"passed", "needs_review"}:
                reasons = verification_reasons(item.request, decision)
                if reasons:
                    try:
                        verify_request, verify_model, verify_recorded = _prepare_secondary_review(
                            db, run, item.claim, item.request, decision, reasons,
                        )
                    except ReviewFailure as exc:
                        db.rollback()
                        final_decision, meta = _apply_verify_outcome(
                            decision, reasons=reasons, thinking_level=None,
                            verified=False, issues=[], error_message=exc.message, failure_code=exc.code,
                            skip_reason=exc.code if exc.code.startswith("secondary_review_") else None,
                        )
                        item.post_repair_verification = meta
                        save_or_mark_changed(item, final_decision)
                        return
                    item.phase = "verify"
                    item.pending_decision = decision
                    item.verify_reasons = reasons
                    item.verify_thinking_level = verify_recorded
                    item.verify_request = verify_request
                    item.verify_model = verify_model
                    dispatch_verify(pool, item, verify_model)
                    return
            save_or_mark_changed(item, decision)
            return
        assert error is not None
        item.last_error = error
        attempt["code"] = error.code
        if attempt.get("response_format") == "json_schema":
            attempt["failure_message"] = error.message
        item.attempts.append(attempt)
        retry, item.retry_feedback, item.thinking_override = _retry_plan(
            run, item.claim, item.request, item.model, error, attempt, item.retry_feedback, item.thinking_override,
        )
        try:
            _note_attempt(db, run, item.claim, attempt, retry=retry)
        except _CandidateChanged:
            _mark_changed(db, run, item.claim)
            return
        if retry:
            item.not_before = time.monotonic() + attempt.get("retry_delay_seconds", _retry_delay(run, item.claim, error.code))
            retry_queue.append(item)
            return
        save_or_mark_changed(item, failure_decision(error))

    with ThreadPoolExecutor(
        max_workers=min(concurrency, len(run.candidate_ids)),
        thread_name_prefix="ai-review-net",
    ) as pool:
        try:
            while pending_ids or retry_queue or in_flight:
                now = time.monotonic()
                while len(in_flight) < concurrency:
                    ready_idx = next((idx for idx, it in enumerate(retry_queue) if it.not_before <= now), None)
                    if ready_idx is not None:
                        queued = retry_queue.pop(ready_idx)
                        if queued.phase == "verify":
                            dispatch_verify(pool, queued, queued.verify_model)
                        else:
                            dispatch_attempt(pool, queued)
                    elif pending_ids and len(in_flight) + len(retry_queue) < concurrency:
                        # 统一约束在途与等待重试的已准备请求总数 <= concurrency，防止大卷上游连续报错时图片滞留内存。
                        start_next_candidate(pool, pending_ids.pop(0))
                    else:
                        break
                if in_flight:
                    timeout = None
                    if retry_queue and len(in_flight) < concurrency:
                        soonest = min(it.not_before for it in retry_queue)
                        timeout = max(0.05, soonest - time.monotonic())
                    done, _ = wait(list(in_flight.keys()), timeout=timeout, return_when=FIRST_COMPLETED)
                    for fut in done:
                        item = in_flight.pop(fut)
                        handle_completed(pool, item, fut)
                elif retry_queue:
                    soonest = min(it.not_before for it in retry_queue)
                    sleep_for = soonest - time.monotonic()
                    if sleep_for > 0:
                        time.sleep(sleep_for)
        finally:
            # 异常退出时先回滚释放可能持有的任务行锁，再等待已发出的纯网络 Future 收敛，避免阻塞取消/重试/重开。
            _rollback_quietly(db)
            for fut in list(in_flight.keys()):
                try:
                    failure = fut.exception()
                except CancelledError:
                    logger.debug("AI review request cancelled during executor cleanup")
                    continue
                if isinstance(failure, Exception):
                    logger.debug("AI review request failed during executor cleanup: %s", type(failure).__name__)
                elif failure is not None:
                    raise failure


def run_ai_review(db, job_id, *, reviewer=None, post_repair_verifier=None) -> None:
    """仅对新冻结策略逐题审核；本卷存在独立审核报错时阻断后续流程，取消/重开/并行占用抛 Superseded。"""
    try:
        with ExitStack() as lifetime:
            concurrency = _ai_review_max_concurrency(db) if reviewer is None else 1
            run = _claim_run(db, job_id, lifetime=lifetime, prioritize_heavy=concurrency > 1)
            if run is None:
                return
            if concurrency > 1 and len(run.candidate_ids) > 1:
                _run_candidates_concurrently(db, run, concurrency=concurrency)
            else:
                for candidate_id in run.candidate_ids:
                    claim = _claim_candidate(db, run, candidate_id)
                    if claim is not None:
                        _run_candidate(db, run, claim, reviewer, post_repair_verifier=post_repair_verifier)
            _finish(db, run)
    except BaseException:
        _rollback_quietly(db)
        raise


class _BackfillJobView:
    """为单题补解析审核提供只读的注解版 stage_inputs 视图，不改写原 ImportJob 行。"""

    def __init__(self, job: ImportJob, stage_inputs: dict) -> None:
        self._job = job
        self.stage_inputs = stage_inputs

    def __getattr__(self, name: str):
        return getattr(self._job, name)


_PROTECTED_STEM_FIELDS = ("stem_text", "options_json", "question_type")


def _non_solution_figures(figures: object) -> list[dict]:
    if not isinstance(figures, list):
        return []
    return [deepcopy(item) for item in figures if isinstance(item, dict) and item.get("role") != "solution"]


def _guard_backfill_decision(candidate, decision: Decision) -> Decision:
    """补解析审核严禁改写原有题干、选项、题型及非解析配图；若模型提议改动则保留原题并转人工。"""
    if not decision.corrections:
        return decision
    blocked = any(field in decision.corrections for field in _PROTECTED_STEM_FIELDS)
    filtered = {k: deepcopy(v) for k, v in decision.corrections.items() if k not in _PROTECTED_STEM_FIELDS}
    if "figures" in filtered:
        if _non_solution_figures(filtered["figures"]) != _non_solution_figures(getattr(candidate, "figures", None)):
            blocked = True
            filtered.pop("figures", None)
    if not blocked:
        return decision
    return replace(
        decision,
        status="needs_review",
        corrections=filtered,
        issues=[
            *decision.issues,
            {
                "code": "backfill_stem_mutation_blocked",
                "message": "补解析审核建议修改原题干、选项或题干配图，已保持原题不变并转人工核对",
            },
        ],
    )


def _build_backfill_review_inputs(
    job: ImportJob,
    candidate: QuestionCandidate,
    *,
    primary_binding: dict,
    secondary_binding: dict | None,
    secondary_skip_reason: str | None,
    secondary_policy: str | None = None,
) -> dict:
    inputs = deepcopy(dict(job.stage_inputs or {}))
    inputs["pipeline_version"] = PIPELINE_ZJW_QUESTION
    inputs["source_edition"] = "annotated"
    inputs["zjw_review_policy"] = ZJW_REVIEW_POLICY
    if getattr(candidate, "notes_text", None) or inputs.get("zjw_notes_policy"):
        inputs["zjw_notes_policy"] = "zjw-notes-v1"
    review_cfg: dict = {
        "schema": SCHEMA,
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "resolution_policy": ZJW_RESOLUTION_POLICY,
        "binding": deepcopy(primary_binding),
        "secondary_review": deepcopy(secondary_binding),
        "secondary_review_skip_reason": secondary_skip_reason,
    }
    if secondary_policy is not None:
        review_cfg["secondary_review_policy"] = secondary_policy
    inputs[_NAMESPACE] = review_cfg
    return inputs


def review_backfilled_candidate(
    db,
    job: ImportJob,
    candidate: QuestionCandidate,
    *,
    reviewer=None,
    post_repair_verifier=None,
    review_binding: dict | None = None,
    secondary_binding: dict | None = None,
    secondary_skip_reason: str | None = None,
) -> str:
    """针对补解析后的单题运行独立 AI 审核（允许 job 已完结、严禁改写原题），返回审核状态。"""
    primary_binding = review_binding
    if primary_binding is None:
        primary_binding, _reason = resolve_binding_sync(
            db, REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_ZJW_QUESTION,
        )
    if primary_binding is None:
        candidate.status = CandidateStatus.review_required
        db.flush()
        return "skipped"

    sec_binding = secondary_binding
    sec_reason = secondary_skip_reason
    sec_policy: str | None = SECONDARY_REVIEW_POLICY_ADJUDICATE
    if sec_binding is None and sec_reason is None:
        if not import_secondary_review_enabled_sync(db):
            from app.services.imports.ai_review_config import SECONDARY_REVIEW_POLICY_OFF
            sec_policy = SECONDARY_REVIEW_POLICY_OFF
            sec_reason = SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF
        else:
            sec_binding, sec_reason = resolve_binding_sync(db, SECONDARY_REVIEW_PURPOSE, images=True)
    elif sec_reason == SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF:
        from app.services.imports.ai_review_config import SECONDARY_REVIEW_POLICY_OFF
        sec_policy = SECONDARY_REVIEW_POLICY_OFF
    if sec_binding is not None and sec_binding.get("binding_id") == primary_binding.get("binding_id"):
        sec_binding = None
        sec_reason = "secondary_review_unavailable"

    model = None
    if reviewer is None:
        try:
            model = load_frozen_model(db, primary_binding, purpose=REVIEW_PURPOSE, images=True)
        except (BusinessError, SplitModelError):
            candidate.status = CandidateStatus.review_required
            db.flush()
            return "skipped"

    review_inputs = _build_backfill_review_inputs(
        job, candidate,
        primary_binding=primary_binding,
        secondary_binding=sec_binding,
        secondary_skip_reason=sec_reason,
        secondary_policy=sec_policy,
    )
    review_job = _BackfillJobView(job, review_inputs)
    evidence_initial = deepcopy(_mapping(candidate.split_evidence))
    original_snapshot = content_snapshot(candidate)
    input_content_hash = content_hash_of(candidate)
    source_fp = _material_pointer(candidate, review_job)
    config_fp = _configuration(review_inputs)
    input_fp = canonical_hash({
        "config": config_fp,
        "source": source_fp,
        "bundle": evidence_initial.get("bundle_hash"),
        "content": input_content_hash,
    })
    blockers = tuple(_blockers(candidate, review_job))
    logical_call_id = uuid.uuid4()
    run_shim = SimpleNamespace(
        job_id=job.id,
        config_fingerprint=config_fp,
        binding=primary_binding,
        secondary_review=sec_binding,
        secondary_review_skip_reason=sec_reason,
        current_verify_ids=(),
        current_secondary=None,
        recovery_candidate_ids=(),
        recovery_parameters=None,
        pdf_guarded=False,
    )
    claim_shim = SimpleNamespace(
        candidate_id=candidate.id,
        version=int(candidate.version),
        content_hash=input_content_hash,
        bundle_hash=evidence_initial.get("bundle_hash"),
        question_key=evidence_initial.get("question_key"),
        source_fingerprint=source_fp,
        input_fingerprint=input_fp,
        original=original_snapshot,
        blockers=blockers,
        primary_binding=primary_binding,
        primary_attempt=None,
    )

    request, attempts, post_repair_verification = None, [], None
    try:
        try:
            request = prepare_request(db, review_job, candidate, binding=primary_binding)
        except (BusinessError, ImportStageError, ValueError, KeyError, TypeError, OSError) as exc:
            raise ReviewFailure("ai_review_source_invalid", "审核来源图片或输入无法完整核验，请人工核对") from exc
        if not source_fp:
            raise ReviewFailure("ai_review_source_invalid", "本题当前来源材料或确认版本无效")
        max_attempts = int((primary_binding.get("request_parameters") or {}).get("max_attempts", 1))
        retry_feedback: str | None = None
        thinking_override: str | None = None
        number = 0
        # 外部模型请求前释放读取锁，避免长时间持锁。
        db.flush()
        while True:
            number += 1
            if number > max_attempts:
                raise ReviewFailure("ai_review_budget_exhausted", "本题审核调用次数已用尽，请人工核对")
            attempt: dict = {"number": number, "status": "failed"}
            if number == 1:
                thinking_override = initial_thinking_level(
                    request, primary_binding, model, blockers=blockers, number=1,
                )
            if thinking_override is not None:
                attempt["thinking_level"] = thinking_override
            if reviewer is None and model is not None:
                attempt["response_format"] = _review_transport(run_shim, model, request)
            attempt_request = _with_retry_feedback(request, retry_feedback)
            error = None
            try:
                raw = (
                    reviewer(deepcopy(attempt_request))
                    if reviewer is not None
                    else _network_review(
                        run_shim, model, attempt_request, logical_call_id,
                        thinking_level_override=thinking_override,
                    )
                )
                attempt["raw_result"] = sanitize_jsonb_payload(private_raw_result(raw))
                all_blockers = [*blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])]
                decision = evaluate_response(raw, request, blockers=all_blockers, live=reviewer is None)
                validate_repair_corrections(decision.corrections)
                decision = _guard_backfill_decision(candidate, decision)
            except (SQLAlchemyError, ImportStageSuperseded):
                raise
            except ReviewFailure as exc:
                error = exc
            except Exception as exc:
                error = _call_failure(exc)
            if error is None:
                attempt["status"] = "received"
                attempts.append(attempt)
                break
            attempt["code"] = error.code
            if attempt.get("response_format") == "json_schema":
                attempt["failure_message"] = error.message
            attempts.append(attempt)
            if number >= max_attempts:
                raise error
            retry, retry_feedback, thinking_override = _retry_plan(
                run_shim, claim_shim, request, model, error, attempt, retry_feedback, thinking_override,
            )
            if not retry:
                raise error
            if attempt.get("retry_action") == "backoff" and attempt.get("retry_delay_seconds"):
                time.sleep(float(attempt["retry_delay_seconds"]))

        if decision.status in {"passed", "needs_review"}:
            reasons = verification_reasons(request, decision)
            if reasons:
                verify_recorded = None
                try:
                    verify_request, verify_model, verify_recorded = _prepare_secondary_review(
                        db, run_shim, claim_shim, request, decision, reasons,
                        injected=post_repair_verifier is not None,
                    )
                    if reviewer is not None and post_repair_verifier is None:
                        raise ReviewFailure("secondary_review_unavailable", "未提供离线二次审核器，已转人工核对")
                    verify_attempts = 0
                    verify_feedback: str | None = None
                    verify_logical_id = uuid.uuid5(logical_call_id, SECONDARY_REVIEW_PURPOSE)
                    all_blockers = [*blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])]
                    while True:
                        verify_attempts += 1
                        v_attempt: dict = {"number": len(attempts) + 1, "status": "failed", "phase": "verify"}
                        if post_repair_verifier is None:
                            v_attempt["response_format"] = _review_transport(run_shim, verify_model, verify_request)
                        v_attempt_request = _with_retry_feedback(verify_request, verify_feedback)
                        try:
                            v_raw = (
                                post_repair_verifier(deepcopy(v_attempt_request))
                                if post_repair_verifier is not None
                                else _network_review(run_shim, verify_model, v_attempt_request, verify_logical_id)
                            )
                            v_attempt["raw_result"] = sanitize_jsonb_payload(private_raw_result(v_raw))
                            decision, post_repair_verification = _evaluate_secondary_response(
                                request, decision, verify_request, v_raw,
                                blockers=all_blockers, reasons=reasons,
                                thinking_level=verify_recorded, live=post_repair_verifier is None,
                            )
                            v_attempt["status"] = "received"
                            attempts.append(v_attempt)
                            decision = _guard_backfill_decision(candidate, decision)
                            break
                        except (SQLAlchemyError, ImportStageSuperseded):
                            raise
                        except Exception as exc:
                            err = exc if isinstance(exc, ReviewFailure) else _call_failure(exc)
                            v_attempt["code"] = err.code
                            retry, delay = _verify_retry_plan(
                                run_shim, claim_shim, err, v_attempt, verify_attempts,
                                live=post_repair_verifier is None,
                                verify_request=verify_request,
                                has_feedback=verify_feedback is not None,
                            )
                            if retry and v_attempt.get("retry_action") == "correct":
                                verify_feedback = err.diagnostic
                            attempts.append(v_attempt)
                            if retry:
                                if delay > 0:
                                    time.sleep(delay)
                                continue
                            decision, post_repair_verification = _apply_verify_outcome(
                                decision, reasons=reasons, thinking_level=verify_recorded,
                                verified=False, issues=[], error_message=err.message, failure_code=err.code,
                            )
                            decision = _guard_backfill_decision(candidate, decision)
                            break
                except ReviewFailure as exc:
                    decision, post_repair_verification = _apply_verify_outcome(
                        decision, reasons=reasons, thinking_level=verify_recorded,
                        verified=False, issues=[], error_message=exc.message, skip_reason=exc.code,
                    )
                    decision = _guard_backfill_decision(candidate, decision)
    except ReviewFailure as exc:
        decision = failure_decision(exc)
        post_repair_verification = None

    if request and reference_policy(request) and not is_adjudicate_policy(request) and not is_secondary_off(request) and (
        decision.status == "passed" or decision.corrections or _mapping(post_repair_verification).get("verified")
    ):
        try:
            decision = resolve_reference_review(
                request, decision, evidence=candidate.split_evidence, attempts=attempts,
                blockers=[*blockers, *(_problem_code(item) for item in request["bundle"].get("problems") or [])],
                source_bundle=job.stage_outputs["zjw_questions"]["questions"][evidence_initial["question_key"]]["bundle"],
                verification=_mapping(post_repair_verification), secondary_enabled=sec_binding is not None,
            )
            decision = _guard_backfill_decision(candidate, decision)
        except (ReviewFailure, KeyError, TypeError, ValueError, AttributeError) as exc:
            if post_repair_verification is None:
                decision = failure_decision(ReviewFailure("ai_review_source_invalid", "解析来源凭证无效，请人工核对"))
            else:
                decision, post_repair_verification = _apply_verify_outcome(
                    decision, reasons=post_repair_verification["reasons"],
                    thinking_level=post_repair_verification.get("thinking_level"), verified=False, issues=[],
                    error_message=exc.message if isinstance(exc, ReviewFailure) else "二次审核或解析来源凭证无效",
                    failure_code=exc.code if isinstance(exc, ReviewFailure) else "ai_review_post_repair_verify_invalid",
                )
    elif (request and reference_policy(request) and (is_adjudicate_policy(request) or is_secondary_off(request))
            and (decision.status == "passed" or decision.corrections)):
        try:
            check_reference_source(
                request, candidate.split_evidence,
                job.stage_outputs["zjw_questions"]["questions"][evidence_initial["question_key"]]["bundle"],
                {**request["candidate"], **decision.corrections},
            )
        except (ReviewFailure, KeyError, TypeError, ValueError, AttributeError) as exc:
            if post_repair_verification is None:
                decision = failure_decision(ReviewFailure("ai_review_source_invalid", "解析来源凭证无效，请人工核对"))
            else:
                decision, post_repair_verification = _apply_verify_outcome(
                    decision, reasons=post_repair_verification["reasons"],
                    thinking_level=post_repair_verification.get("thinking_level"), verified=False, issues=[],
                    error_message=exc.message if isinstance(exc, ReviewFailure) else "二次审核或解析来源凭证无效",
                    failure_code=exc.code if isinstance(exc, ReviewFailure) else "ai_review_post_repair_verify_invalid",
                )
    if decision.additions:
        decision = failure_decision(ReviewFailure("ai_review_generation_forbidden", "图文审核不能自动生成答案或解析，请人工核对"))
    is_repair = bool(
        request is not None
        and request.get("response_schema") in {
            TRANSCRIPTION_V4_SCHEMA, TRANSCRIPTION_V5_SCHEMA, TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA,
        }
        and _mapping(decision.result).get("schema_version") == request.get("response_schema")
    )
    if decision.corrections and not is_repair:
        decision = failure_decision(ReviewFailure("ai_review_invalid_response", "旧版审核建议不能自动应用，请人工核对"))
    if decision.status == "passed" or decision.corrections or _mapping(decision.result).get(SOLUTION_REGENERATION_KEY):
        try:
            if request is None:
                raise ReviewFailure("ai_review_source_invalid", "审核来源请求缺失")
            recheck_materials(db, review_job, candidate, request)
        except (ReviewFailure, BusinessError, ImportStageError, ValueError, KeyError, TypeError, OSError):
            decision = failure_decision(ReviewFailure("ai_review_source_invalid", "审核来源材料无法重新核验，请人工核对"))

    evidence = deepcopy(_mapping(candidate.split_evidence))
    old_record = deepcopy(_mapping(evidence.get(_NAMESPACE)))
    provenance = _original_provenance(candidate, original_snapshot)
    stamp = _now().isoformat()
    if is_repair and decision.status in {"passed", "needs_review"}:
        _apply_transcription_corrections(db, candidate, evidence, provenance, decision, request=request)
        if request["response_schema"] in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA):
            marker = _mapping(decision.result).get(SOLUTION_REGENERATION_KEY)
            if marker is None:
                provenance.pop(SOLUTION_REGENERATION_KEY, None)
            else:
                provenance[SOLUTION_REGENERATION_KEY] = deepcopy(marker)
    evidence.pop("system_approval", None)
    evidence["content_hash"] = content_hash_of(candidate)
    evidence["content_provenance"] = provenance
    record = {
        "schema": SCHEMA,
        "status": decision.status,
        "issues": decision.issues,
        "checks": decision.checks,
        "bundle_hash": evidence_initial.get("bundle_hash"),
        "input_content_hash": input_content_hash,
        "content_hash": evidence["content_hash"],
        "model": public_model(primary_binding),
        "reviewed_at": stamp,
        "candidate_id": str(candidate.id),
        "job_id": str(job.id),
        "candidate_version": int(candidate.version),
        "result_version": int(candidate.version) + 1,
        "config_fingerprint": config_fp,
        "source_fingerprint": source_fp,
        "input_fingerprint": input_fp,
        "model_calls": len(attempts),
        "logical_call_id": str(logical_call_id),
        "_original_content": original_snapshot,
        "_primary_content": old_record.get("_primary_content", old_record.get("_original_content", original_snapshot)),
        "_validated_response": decision.response,
        "_attempts": attempts,
        "_source_context": deepcopy(request["source_context"]) if request else source_context(review_job),
        "_input_provenance": deepcopy(request["content_provenance"]) if request else candidate_content_provenance(candidate),
        "_bundle": deepcopy(request["bundle"]) if request else None,
        "_image_manifest": image_manifest(request) if request else [],
    }
    if request is not None and request.get("response_schema") is not None:
        record["response_schema"] = request["response_schema"]
    if request and request.get("response_schema") == TRANSCRIPTION_V7_SCHEMA:
        record["_whole_text_actions"] = True
        record["_formula_index_guard"] = True
    if decision.result is not None:
        record["result"] = deepcopy(decision.result)
    if post_repair_verification is not None:
        record["post_repair_verification"] = deepcopy(post_repair_verification)
        if sec_binding:
            record["post_repair_verification"]["model_name"] = sec_binding["model_name"]
    if request and post_repair_verification and post_repair_verification.get("verified") and sec_binding:
        record["_secondary_receipt"] = secondary_receipt(record, sec_binding)
    if old_record:
        history = old_record.pop("_history", [])
        record["_history"] = [*(history if isinstance(history, list) else []), old_record]
    evidence[_NAMESPACE] = record
    candidate.split_evidence = evidence
    if decision.status != "passed":
        candidate.status = CandidateStatus.review_required
    db.flush()
    return decision.status
