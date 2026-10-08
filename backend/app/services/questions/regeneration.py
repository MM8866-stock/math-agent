"""单题修复与持久 outbox。拒绝记录保留；模型成功只产生待审新候选。

outbox 和建议存在 candidate.split_evidence 中，和审核事务一起提交。
queued 由 beat 重投；running 超时只标记失败，必须显式重试，不自动重调模型。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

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
        "recognition_review" in evidence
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


async def queue_regeneration(
    db, candidate, identity, *, bundle_hash=None, content_hash=None, reason=None,
    retry_only=False,
):
    if candidate.status is not CandidateStatus.rejected or not is_active_candidate(
        candidate
    ):
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Only current rejected candidates can be repaired",
        )
    assert_review_tokens(candidate, bundle_hash, content_hash)
    evidence = dict(candidate.split_evidence or {})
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
        return False
    # The single-candidate endpoint only retries an existing failed request.
    # A new rejection round must be confirmed through the complete paper snapshot.
    if retry_only and (not previous.get("id") or previous.get("status") != "failed"):
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "此题尚无失败的重生成任务，请通过试卷确认统一启动本轮拒绝题修复",
        )
    advice = rejection_advice(
        reason if reason is not None else await saved_advice(db, candidate)
    )
    job = await db.get(ImportJob, candidate.import_job_id)
    paper = await db.get(Paper, job.paper_id)
    token = str(uuid.uuid4())
    evidence["rejection_reason"] = advice
    evidence["regeneration"] = {
        "id": token,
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
            }
        ),
    }
    candidate.split_evidence = evidence
    db.add(
        AuditEvent(
            entity_type="question_candidate",
            entity_id=candidate.id,
            action="review.regeneration_queued",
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
        or candidate.status is not CandidateStatus.rejected
        or result_id not in {request["paper_result_job_id"], str(job.id)}
        or _digest(job.stage_inputs or {}) != request["job_inputs_hash"]
    ):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT, "原卷结果已变更，请刷新审核列表"
        )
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
    try:
        if candidate.version != request["source_version"] + 1:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "原候选版本已变更")
        bundle = _assert_current(db, candidate, job, paper, request)
        advice = candidate.split_evidence["rejection_reason"]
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
        if candidate.version != running_version:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "原候选版本已变更")
        _assert_current(db, candidate, job, paper, request)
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
        child.split_evidence = {
            **child.split_evidence,
            "regenerated_from_id": str(candidate.id),
            "generation_id": generation_id,
            "requires_human_review": True,
            "regeneration": {"status": "completed", "error": None},
        }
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
        persist_failure(db, candidate_id, generation_id, message)
        return {"status": "failed", "error": message}


def persist_failure(db, candidate_id, generation_id, message):
    locked = _locked(db, candidate_id)
    if locked is None:
        return
    candidate, _, _ = locked
    current = dict((candidate.split_evidence or {}).get("regeneration") or {})
    if current.get("id") == generation_id and current.get("status") in {
        "queued",
        "running",
    }:
        current.update(status="failed", error=message)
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

    instruction = repair_instruction(candidate, advice)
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
    queued = []
    now = datetime.now(timezone.utc)
    for row in rows:
        request = (row.split_evidence or {})["regeneration"]
        if request["status"] == "queued":
            queued.append((str(row.id), request["id"]))
        elif now - datetime.fromisoformat(request["started_at"]) > timedelta(
            seconds=RUN_LEASE_SECONDS
        ):
            persist_failure(
                db, row.id, request["id"], "重生成执行中断或超时，请显式重试"
            )
    db.rollback()
    return queued
