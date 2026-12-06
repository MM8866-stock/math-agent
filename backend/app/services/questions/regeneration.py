"""单题修复与持久 outbox。拒绝记录保留；模型成功只产生待审新候选。

outbox 和建议存在 candidate.split_evidence 中，和审核事务一起提交。
queued 由 beat 重投；running 超时只标记失败，必须显式重试，不自动重调模型。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, update
from sqlalchemy.orm.attributes import set_committed_value

from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportJob,
    ImportJobStatus,
    Paper,
    QuestionCandidate,
)
from app.services.questions.source_review import (
    SUPERSEDED_SOURCE_ORDER_BASE,
    assert_review_tokens,
    content_hash_of,
    is_active_candidate,
    load_current_bundle,
    reviewable_job_clause,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import get_trace_id, new_trace_id, normalize_trace_id, trace_context

RUN_LEASE_SECONDS = 1800


def regeneration_fields(candidate):
    evidence = candidate.split_evidence or {}
    request = evidence.get("regeneration") or {}
    return {
        "rejection_reason": evidence.get("rejection_reason"),
        "regeneration_status": request.get("status"),
        "regeneration_error": request.get("error"),
        "regenerated_from_id": evidence.get("regenerated_from_id"),
    }


def rejection_advice(reason):
    value = (reason or "").strip()
    if not value or len(value) > 4000:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "请填写非空审核建议（最多 4000 字符）"
        )
    return value


def store_rejection_advice(candidate, reason):
    from app.services.imports.recognition import REUSE_POLICY

    if candidate.status is not CandidateStatus.rejected:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE, "Only rejected candidates can be repaired"
        )
    request = (candidate.split_evidence or {}).get("regeneration") or {}
    if request.get("id") and request.get("status") in {
        "queued",
        "running",
        "completed",
    }:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "This repair request is already queued or completed",
        )
    evidence = {
        **(candidate.split_evidence or {}),
        "rejection_reason": rejection_advice(reason),
    }
    approval = evidence.get("human_approval") or {}
    # Called under the candidate mutation locks. Advice changes no source/content;
    # carry a still-current human rejection across this one metadata-only version.
    # Never repair a stale decision or authenticate edited content by doing so.
    if (
        ("recognition_review" in evidence or evidence.get("reuse_policy") == REUSE_POLICY)
        and approval.get("decision") == "reject"
        and candidate.reviewed_by is not None
        and str(approval.get("actor_user_id")) == str(candidate.reviewed_by)
        and type(approval.get("result_version")) is int
        and approval["result_version"] == candidate.version
        and evidence.get("bundle_hash")
        and approval.get("bundle_hash") == evidence["bundle_hash"]
        and approval.get("content_hash") == evidence.get("content_hash") == content_hash_of(candidate)
    ):
        evidence["human_approval"] = {**approval, "result_version": candidate.version + 1}
    candidate.split_evidence = evidence


async def saved_advice(db, candidate):
    value = (candidate.split_evidence or {}).get("rejection_reason")
    if value:
        return value
    if candidate.status is not CandidateStatus.rejected:
        return None
    return await db.scalar(
        select(AuditEvent.reason)
        .where(
            AuditEvent.candidate_id == candidate.id,
            AuditEvent.action == "review.rejected",
            AuditEvent.reason.is_not(None),
            AuditEvent.reason != "",
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )


def _assert_reparseable_source(candidate):
    if (candidate.split_evidence or {}).get("reuse", {}).get("status") == "needs_recrop":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁框漏内容须先退回裁剪，不能重解析补回框外内容")


async def queue_regeneration(
    db, candidate, identity, *, bundle_hash=None, content_hash=None, reason=None,
    reparse_operation=None, configuration_hash=None,
):
    from app.services.imports.recognition import reuse_enabled
    from app.services.questions.visual_reparse import assert_available
    evidence = dict(candidate.split_evidence or {})
    if evidence.get("source_type") == "pdf_manual":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "人工恢复材料请补录或重开裁剪，不能调用模型重生成")
    if reparse_operation is not None and str(reparse_operation) in (evidence.get("reparse_operations") or []):
        return False
    job = await db.get(ImportJob, candidate.import_job_id)
    reparse = reparse_operation is not None
    if reparse:
        assert_available(candidate, job)
    else:
        if candidate.status not in {CandidateStatus.rejected} or not is_active_candidate(candidate):
            raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Only current unapproved candidates can be repaired")
        if reuse_enabled(job.stage_inputs):
            _assert_reparseable_source(candidate)
    assert_review_tokens(candidate, bundle_hash, content_hash)
    previous = evidence.get("regeneration") or {}
    if previous.get("id") and previous.get("status") in {
        "queued",
        "running",
        "completed",
    }:
        if reason is not None and rejection_advice(reason) != evidence.get(
            "rejection_reason"
        ):
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT, "Queued advice cannot be changed"
            )
        if reparse:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "本候选已有重解析操作，请等待或刷新")
        return False
    # 首次修复和失败重试都由显式确认触发；持久 outbox 仍拦截已排队的同一轮请求。
    advice = rejection_advice(
        reason if reason is not None else await saved_advice(db, candidate)
    )
    snapshot = None
    if reparse:
        from app.services.questions.visual_reparse import freeze_configuration, digest
        if not configuration_hash:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "新重解析操作必须先预览并提交 configuration_hash")
        try:
            snapshot = await freeze_configuration(db)
        except BusinessError as exc:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "视觉用途配置已变化或不可用，请重新预览并确认") from exc
        if digest(snapshot) != configuration_hash:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "视觉用途配置已变化，请重新预览并确认")
    job = await db.get(ImportJob, candidate.import_job_id)
    paper = await db.get(Paper, job.paper_id)
    token = str(uuid.uuid4())
    if not reparse:
        evidence["rejection_reason"] = advice
    if previous.get("kind") == "vision_reparse" and previous.get("id"):
        evidence["reparse_history"] = {**evidence.get("reparse_history", {}), previous["id"]: previous}
    if reparse:
        token = str(reparse_operation)
        evidence["reparse_operations"] = [*(evidence.get("reparse_operations") or []), token]
    evidence["regeneration"] = {
        "kind": "vision_reparse" if reparse else "repair",
        **({"operation_snapshot": snapshot, "configuration_hash": configuration_hash,
            "reason": advice, "outbound": {"used": False}} if reparse else {}),
        "id": token,
        "trace_id": get_trace_id() or new_trace_id(),
        "status": "queued",
        "error": None,
        "source_version": candidate.version,
        "bundle_hash": evidence.get("bundle_hash"),
        "content_hash": evidence.get("content_hash"),
        "paper_result_job_id": str(paper.current_result_job_id)
        if paper.current_result_job_id
        else None,
        "job_inputs_hash": _digest(job.stage_inputs or {}),
        "source_order": candidate.source_order,
        "queued_at": datetime.now(timezone.utc).isoformat(),
        "requested_by": str(identity.user_id),
        "input_fingerprint": _digest(
            {
                "bundle": evidence.get("bundle_hash"),
                "content": evidence.get("content_hash"),
                "advice": advice,
                "generation": token,
                "inputs": job.stage_inputs,
                **({"configuration_hash": configuration_hash} if reparse else {}),
            }
        ),
    }
    candidate.split_evidence = evidence
    db.add(
        AuditEvent(
            entity_type="question_candidate",
            entity_id=candidate.id,
            action="review.regeneration_queued",
            trace_id=evidence["regeneration"]["trace_id"],
            request_id=evidence["regeneration"]["trace_id"],
            candidate_id=candidate.id,
            actor_user_id=identity.user_id,
            actor_role=identity.role.value,
            import_job_id=job.id,
            paper_id=paper.id,
            reason=advice,
            evidence={"generation_id": token},
        )
    )
    await db.flush()
    return True


def _digest(value):
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode()
    ).hexdigest()


def _locked(db, candidate_id):
    # Same global lock order as candidate_for_mutation: job -> paper -> candidate.
    candidate = db.get(QuestionCandidate, candidate_id, populate_existing=True)
    if candidate is None:
        return None
    job = db.get(
        ImportJob, candidate.import_job_id, with_for_update=True, populate_existing=True
    )
    paper = db.get(Paper, job.paper_id, with_for_update=True, populate_existing=True)
    candidate = db.get(
        QuestionCandidate, candidate_id, with_for_update=True, populate_existing=True
    )
    return candidate, job, paper


def _assert_current(db, candidate, job, paper, request):
    visible = db.scalar(
        select(ImportJob.id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .where(ImportJob.paper_id == paper.id, reviewable_job_clause())
        .order_by(ImportJob.created_at.desc(), ImportJob.id.desc())
        .limit(1)
    )
    result_id = (
        str(paper.current_result_job_id) if paper.current_result_job_id else None
    )
    if (
        visible != job.id
        or job.cancel_requested
        or job.status is ImportJobStatus.cancelled
        or not is_active_candidate(candidate)
        or candidate.status not in ({CandidateStatus.review_required, CandidateStatus.rejected} if request.get("kind") in {"mineru_reparse", "vision_reparse"} else {CandidateStatus.rejected})
        or result_id not in {request["paper_result_job_id"], str(job.id)}
        or _digest(job.stage_inputs or {}) != request["job_inputs_hash"]
    ):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT, "原卷结果已变更，请刷新审核列表"
        )
    if request.get("kind") == "vision_reparse":
        from app.services.questions.visual_reparse import job_ready_for_visual_reparse
        if not job_ready_for_visual_reparse(job):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "整卷尚在处理或分流中，请刷新审核列表")
    evidence = candidate.split_evidence or {}
    if (
        evidence.get("bundle_hash") != request["bundle_hash"]
        or evidence.get("content_hash") != request["content_hash"]
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "原题材料或内容已变更")
    return load_current_bundle(db, job, candidate, expected_hash=request["bundle_hash"])


def _save_request(candidate, request):
    candidate.split_evidence = {
        **(candidate.split_evidence or {}),
        "regeneration": request,
    }


def _ensure_request_trace(db, candidate, request):
    """调用方持有原候选行锁；补关联信息不能推进 candidate.version。

    旧 generation 用自身 ID 作确定性兜底，而非恢复请求／对账消息的 trace。
    Core 更新仅补 JSON trace，保留 updated_at；事务仍由原业务入口提交。
    """
    trace_id = normalize_trace_id(request.get("trace_id"))
    if trace_id is not None:
        return trace_id
    try:
        trace_id = uuid.UUID(str(request["id"])).hex
    except (KeyError, TypeError, ValueError, AttributeError):
        trace_id = _digest({"generation_id": request.get("id")})[:32]
    trace_id = normalize_trace_id(trace_id) or _digest({"generation_id": request.get("id")})[:32]
    request["trace_id"] = trace_id
    evidence = {**(candidate.split_evidence or {}), "regeneration": dict(request)}
    table = QuestionCandidate.__table__
    with db.no_autoflush:
        db.execute(
            update(table)
            .where(table.c.id == candidate.id)
            .values(split_evidence=evidence, updated_at=table.c.updated_at)
        )
    set_committed_value(candidate, "split_evidence", evidence)
    return trace_id


def regeneration_dispatch_trace(db, candidate_id, generation_id):
    """实际发送前核对当前 generation，旧消息不得借用新一轮 trace。"""
    locked = _locked(db, candidate_id)
    if locked is None:
        db.rollback()
        return None
    candidate, _, _ = locked
    request = dict((candidate.split_evidence or {}).get("regeneration") or {})
    if request.get("id") != generation_id or request.get("status") != "queued":
        db.rollback()
        return None
    trace_id = _ensure_request_trace(db, candidate, request)
    db.commit()  # 兼容旧记录：补值落库后再发送，不在外部网络操作中持锁。
    return trace_id


def run_regeneration(db, candidate_id, generation_id, *, extractor=None):
    """Each delivery is fenced by its generation ID. No job-level reprocess calls."""
    locked = _locked(db, candidate_id)
    if locked is None:
        return {"status": "not_found"}
    candidate, job, paper = locked
    request = dict((candidate.split_evidence or {}).get("regeneration") or {})
    if request.get("id") != generation_id or request.get("status") != "queued":
        db.rollback()
        return {"status": request.get("status", "stale")}
    trace_id = _ensure_request_trace(db, candidate, request)
    with trace_context(trace_id, stage="question_regeneration.execute"):
        return _run_regeneration(
            db, candidate, job, paper, request, generation_id, extractor=extractor
        )


def _run_regeneration(db, candidate, job, paper, request, generation_id, *, extractor):
    candidate_id = candidate.id
    try:
        if candidate.version != request["source_version"] + 1:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "原候选版本已变更")
        bundle = _assert_current(db, candidate, job, paper, request)
        advice = request["reason"] if request.get("kind") == "vision_reparse" else candidate.split_evidence["rejection_reason"]
        request.update(
            status="running", started_at=datetime.now(timezone.utc).isoformat()
        )
        _save_request(candidate, request)
        db.flush()
        running_version = candidate.version
        db.commit()  # release object locks before any external HTTP call
        result = recognize_repair(
            db,
            job,
            bundle,
            request["source_order"],
            advice,
            candidate,
            extractor=extractor,
        )
        db.rollback()  # release read/model-binding locks and refresh the source snapshot
        candidate, job, paper = _locked(db, candidate_id)
        current = (candidate.split_evidence or {}).get("regeneration") or {}
        if current.get("id") != generation_id or current.get("status") != "running":
            db.rollback()
            return {"status": "stale"}
        expected_version = running_version + (1 if request.get("kind") == "vision_reparse" else 0)
        if candidate.version != expected_version:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "原候选版本已变更")
        _assert_current(db, candidate, job, paper, request)
        request = dict(current)  # retain the committed outbound reservation
        from app.services.imports.recognition import reuse_enabled
        if reuse_enabled(job.stage_inputs):
            from app.services.imports.question_source_bundle import bundle_input_fingerprint
            # Keep the import cache identity so ordinary resume does not rerun a
            # manual result. Its actual operation/configuration fingerprint is
            # separately retained in result.reuse, never inferred from this key.
            result["input_fingerprint"] = bundle_input_fingerprint(bundle, job.stage_inputs)
        elif request.get("kind") == "vision_reparse":
            if bundle.get("source_type") == "zjw_question":
                # 保留原题在整卷恢复中的来源指纹，单次重解析的操作指纹独立存在 vision_reparse 中。
                result["input_fingerprint"] = (
                    (candidate.split_evidence or {}).get("input_fingerprint")
                    or request["input_fingerprint"]
                )
            else:
                from app.services.imports.stages import extract as _extract_stage

                result["input_fingerprint"] = _extract_stage._input_fingerprint(
                    bundle, job.stage_inputs or {}
                )
        else:
            result["input_fingerprint"] = request["input_fingerprint"]
        order = candidate.source_order
        tombstone = db.scalar(
            select(func.max(QuestionCandidate.source_order)).where(
                QuestionCandidate.import_job_id == job.id
            )
        )
        candidate.source_order = max(tombstone or 0, SUPERSEDED_SOURCE_ORDER_BASE) + 1
        candidate.split_evidence = {
            **candidate.split_evidence,
            "history_source_order": order,
        }
        if request.get("kind") in {"mineru_reparse", "vision_reparse"} and candidate.status is CandidateStatus.review_required:
            candidate.status = CandidateStatus.superseded
        db.flush()  # preserve rejected status/reason; free unique source_order before insert
        if "recognition_review" in (job.stage_inputs or {}):
            from app.services.imports.recognition_execution import write_candidate

            # The repaired suggestion still belongs to the authoritative wrapper,
            # not an old crop bundle. Reuse the production candidate/evidence shape.
            write_candidate(db, job, bundle, result["recognition_values"], None, {})
            child = db.scalar(
                select(QuestionCandidate).where(
                    QuestionCandidate.import_job_id == job.id,
                    QuestionCandidate.source_order == order,
                )
            )
            child.split_evidence = {
                **child.split_evidence,
                "input_fingerprint": request["input_fingerprint"],
            }
        elif bundle.get("source_type") == "zjw_question":
            from app.services.zjw.question_llm import _insert_candidate

            _insert_candidate(db, job, result)
            child = db.scalar(
                select(QuestionCandidate).where(
                    QuestionCandidate.import_job_id == job.id,
                    QuestionCandidate.source_order == order,
                )
            )
        else:
            from app.services.imports.stages.extract import _insert_mineru_candidate

            child = _insert_mineru_candidate(db, job, result)
        if request.get("kind") == "vision_reparse":
            from app.services.questions.visual_reparse import apply_candidate_metadata
            apply_candidate_metadata(child, result, reuse=reuse_enabled(job.stage_inputs))
        child.split_evidence = {
            **child.split_evidence,
            "regenerated_from_id": str(candidate.id),
            "generation_id": generation_id,
            "requires_human_review": True,
            "regeneration": {"status": "completed", "error": None, "trace_id": request["trace_id"]},
            **({"reparse_operations": list((candidate.split_evidence or {}).get("reparse_operations") or [])} if (candidate.split_evidence or {}).get("reparse_operations") else {}),
        }
        if reuse_enabled(job.stage_inputs):
            states = dict(job.stage_states or {})
            state = dict(states.get("extracting_questions") or {})
            questions = dict(state.get("questions") or {})
            questions[bundle["question_key"]] = {**questions.get(bundle["question_key"], {}),
                "status": "succeeded", "input_fingerprint": result["input_fingerprint"],
                "bundle_hash": bundle["bundle_hash"], "result": result}
            states["extracting_questions"] = {**state, "questions": questions}
            job.stage_states = states
        request.update(status="completed", error=None, candidate_id=str(child.id))
        _save_request(candidate, request)
        db.commit()
        return {"status": "completed", "candidate_id": str(child.id)}
    except Exception as exc:
        db.rollback()
        # Never leak model URLs/secrets or raw HTTP responses to the review queue.
        from app.services.imports.stages.extract import safe_extract_error

        message = (
            exc.message if isinstance(exc, BusinessError) else safe_extract_error(exc)
        )
        from app.services.questions.visual_reparse import VisualResultError
        result_evidence = exc.result_evidence if isinstance(exc, VisualResultError) else None
        persist_failure(db, candidate_id, generation_id, message, result_evidence=result_evidence)
        return {"status": "failed", "error": message}


def persist_failure(db, candidate_id, generation_id, message, *, result_evidence=None):
    locked = _locked(db, candidate_id)
    if locked is None:
        return
    candidate, _, _ = locked
    current = dict((candidate.split_evidence or {}).get("regeneration") or {})
    if current.get("id") == generation_id and current.get("status") in {
        "queued",
        "running",
    }:
        trace_id = _ensure_request_trace(db, candidate, current)
        with trace_context(trace_id, stage="question_regeneration.failure"):
            current.update(status="failed", error=message)
            if result_evidence is not None and current.get("kind") == "vision_reparse":
                current["result_evidence"] = result_evidence
            _save_request(candidate, current)
            db.commit()
    else:
        db.rollback()


def repair_instruction(candidate, advice):
    # Advice is data, not a new source or permission to invent an answer.
    return (
        "\n请按审核建议修正同一道原题的识别，不另编题；仍以材料为准，不补造答案或解析。\n"
        + json.dumps(
            {
                "审核建议": advice,
                "旧识别题干": candidate.stem_text,
                "旧识别答案": candidate.answer_text,
                "旧识别解析": candidate.solution_text,
            },
            ensure_ascii=False,
        )
    )


def recognize_repair(db, job, bundle, order, advice, candidate, *, extractor=None):
    from app.services.imports.stages import extract

    request = (candidate.split_evidence or {}).get("regeneration") or {}
    if request.get("kind") == "vision_reparse":
        _assert_reparseable_source(candidate)
        from app.services.questions.visual_reparse import recognize
        return recognize(db, job, bundle, order, advice, candidate, extractor=extractor)
    instruction = repair_instruction(candidate, advice)
    from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, reuse_enabled, reuse_extraction_version
    if reuse_enabled(job.stage_inputs):
        _assert_reparseable_source(candidate)
        from app.services.imports.mineru_reuse import _read_layout, assembled_reuse_evidence, reparse_content, structure
        from app.services.imports.mineru_reuse_content import extract_content
        from app.services.imports.mineru_reuse_labels import require_bundle_roles
        version = reuse_extraction_version(job.stage_inputs)
        request = (candidate.split_evidence or {}).get("regeneration") or {}

        def gate():
            db.rollback()
            locked_candidate, locked_job, paper = _locked(db, candidate.id)
            current = (locked_candidate.split_evidence or {}).get("regeneration") or {}
            if current.get("id") != request.get("id") or current.get("status") != "running":
                raise BusinessError(ErrorCode.VERSION_CONFLICT, "单题重解析操作已过期")
            _assert_current(db, locked_candidate, locked_job, paper, request)
            db.rollback()

        if version == BLOCK_FIELDS_VERSION:
            if request.get("kind") == "mineru_reparse":
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "历史 MinerU 重解析操作不能切换为程序组装")
            prepared = _read_layout(db, job)
            index = extract._bundle_index(db, job.stage_outputs["regions"])
            bundles = [extract._load_confirmed_bundle(db, job, key, digest) for key, digest, _ in index]
            content = extract_content(bundle, prepared, other_bundles=bundles,
                                      block_roles=require_bundle_roles(bundle, prepared["label_context"]))
        else:
            content = reparse_content(db, job, bundle, gate=gate)
        gate()
        result = structure(db, job, bundle, content, order, extractor=extractor, advice=advice, extraction_version=version)
        gate()
        if version == BLOCK_FIELDS_VERSION:
            result["reuse"] = assembled_reuse_evidence(content, result, reason="按有效块角色重新组装；审核建议需人工核对")
        else:
            result["reuse"] = {"status": "reparse_completed", "reason": "人工仅重解析本题", "extraction_version": version}
        return result
    if "recognition_review" in (job.stage_inputs or {}):
        from app.services.imports import recognition_execution as recognition
        from app.clients.split_constants import INDEPENDENT_PURPOSE
        from app.services.imports.recognition import load_frozen_model

        material = recognition.current_material(db, job, bundle["question_key"])
        if material != bundle:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "原题材料已变更")
        images = [recognition.read_asset(db, job, part["asset"]) for part in material["parts"]]
        extract._assert_part_images(material, images)
        # Verify retained source figures too; never pass a wrapper hash to the
        # legacy reader whose metadata is bound to the original source hash.
        for asset in material.get("figure_assets") or []:
            recognition.read_asset(db, job, {
                "artifact_id": asset["artifact_id"], "sha256": asset["sha256"],
            })
        messages = recognition.vision_messages(
            material, images, recognition.FIELDS_PROMPT + instruction
        )
        if extractor is not None:
            raw = extractor(material, images, messages)
        else:
            model = load_frozen_model(
                db, job.stage_inputs["recognition_review"]["bindings"][INDEPENDENT_PURPOSE],
                images=True,
            )
            raw = recognition.call_json(model, messages, purpose=INDEPENDENT_PURPOSE, job_id=job.id)
        return {
            "recognition_values": recognition.strict_question(
                raw, job.stage_inputs.get("source_edition") == "student"
            )
        }

    if bundle.get("source_type") == "zjw_question":
        from app.services.zjw import question_llm as zjw

        prepared = {
            "bundle": bundle,
            "images": [
                zjw.read_zjw_part_bytes(db, job, bundle, part["part_id"])
                for part in bundle["parts"]
            ],
            "assets": [
                {
                    **asset,
                    "image": zjw.read_zjw_part_bytes(
                        db, job, bundle, asset["figure_id"], figure=True
                    ),
                }
                for asset in bundle.get("figure_assets") or []
            ],
            "repair_instruction": instruction,
        }

        def invoke(correction):
            if extractor is not None:
                from app.services.zjw.question_figures import vision_content

                request = [
                    {
                        "role": "user",
                        "content": vision_content(
                            prepared, zjw._vision_prompt(bundle) + instruction
                        ),
                    }
                ]
                return extractor(bundle, prepared["images"], request)
            return extract._run_async(
                zjw._vision(db, job.id, prepared, correction=correction)
            )

        return zjw._recognize_prepared(
            bundle,
            invoke,
            source_order=order,
            edition=(job.stage_inputs or {}).get("source_edition"),
        )

    def invoke(bundle, images, messages):
        messages[0]["content"][0]["text"] += instruction
        if extractor is not None:
            return extractor(bundle, images, messages)
        return extract._run_async(extract._vision_region_extract(db, job, messages))

    return extract._invoke_visual(db, job, bundle, invoke, order)


def recoverable_requests(db):
    rows = db.scalars(
        select(QuestionCandidate)
        .where(
            QuestionCandidate.split_evidence["regeneration"]["status"].astext.in_(
                ("queued", "running")
            )
        )
        .order_by(QuestionCandidate.updated_at, QuestionCandidate.id)
        .limit(200)
    ).all()
    # 后续每个候选分别结束原有事务；先取标识快照，避免 commit 使其余 ORM 行过期。
    deliveries = [(row.id, (row.split_evidence or {})["regeneration"]["id"]) for row in rows]
    db.rollback()
    queued = []
    now = datetime.now(timezone.utc)
    for candidate_id, generation_id in deliveries:
        locked = _locked(db, candidate_id)
        if locked is None:
            db.rollback()
            continue
        candidate, _, _ = locked
        request = dict((candidate.split_evidence or {}).get("regeneration") or {})
        if request.get("id") != generation_id or request.get("status") not in {"queued", "running"}:
            db.rollback()
            continue
        missing_trace = normalize_trace_id(request.get("trace_id")) is None
        trace_id = _ensure_request_trace(db, candidate, request)
        with trace_context(trace_id, stage="question_regeneration.reconcile"):
            if request["status"] == "queued":
                if missing_trace:
                    db.commit()
                else:
                    db.rollback()
                queued.append((str(candidate_id), generation_id))
            elif now - datetime.fromisoformat(request["started_at"]) > timedelta(
                seconds=RUN_LEASE_SECONDS
            ):
                persist_failure(
                    db, candidate_id, generation_id, "重生成执行中断或超时，请显式重试"
                )
            elif missing_trace:
                db.commit()
            else:
                db.rollback()
    return queued
