"""对已向量化候选题执行去重确认和质量分流。"""

from __future__ import annotations

from app.services.imports.worker_leases import attempt_owner

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Question, QuestionCandidate, QuestionEmbedding
from app.services.imports.ai_review_config import REVIEW_POLICY as AI_REVIEW_POLICY, ai_review_enabled
from app.services.imports.ai_review_recovery import (
    assert_recovery_current_sync,
    finish_recovery_pipeline,
    recovery_route_candidates,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION, pipeline_version
from app.services.imports.review_mode import automatic_review_enabled
from app.services.imports.stages.mineru import _lease_expired
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.services.questions.duplicate_matcher import DuplicateDecision, DuplicateMatch, decide_duplicate
from app.services.questions.embeddings import (
    EmbeddingRepositoryError,
    assert_embedding_namespace_readable,
    find_similar_questions,
)
from app.services.questions.publishing import PublishingError, publish_candidate
from app.services.questions.automatic_review import approve_automatically, automatic_candidate_problem, valid_system_decision
from app.services.questions.source_review import finalize_reviewed_import, manual_content_missing
from app.utils.errors import BusinessError, ErrorCode
from app.services.questions.quality_router import ReviewPolicySnapshot, route_quality

ATTEMPT_LEASE_SECONDS = 300
ROUTE_PROGRESS = Decimal("0.8000")


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    token: str
    embedding_version: str | None
    policy: ReviewPolicySnapshot


def run_route(db: Session, job_id: uuid.UUID) -> list[QuestionCandidate]:
    """领取后做去重和质量分流。新版不在这里挂试卷；未自动通过的题只留下审核建议。"""
    try:
        claimed = _claim(db, job_id)
    except ImportStageSuperseded:
        db.rollback()
        raise
    except ImportStageError as error:
        if error.code not in {"ROUTING_IN_PROGRESS", "ROUTING_CANCELLED"}:
            _fail_claim(db, job_id, error)
        raise
    if isinstance(claimed, list):
        return claimed
    try:
        return _publish(db, claimed)
    except ImportStageSuperseded:
        db.rollback()
        raise
    except ImportStageError as error:
        _fail_current(db, claimed, error)
        raise
    except EmbeddingRepositoryError as exc:
        error = _error(exc.code, str(exc), retryable=exc.retryable)
        _fail_current(db, claimed, error)
        raise error from exc
    except Exception as exc:
        error = _error("ROUTING_FAILED", "题目去重与质量分流失败")
        _fail_current(db, claimed, error)
        raise error from exc


def _claim(db: Session, job_id: uuid.UUID) -> _Attempt | list[QuestionCandidate]:
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        db.rollback()
        raise _error("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    assert_recovery_current_sync(db, job)
    state = dict((job.stage_states or {}).get("routing") or {})
    candidates = _candidates(db, job.id)
    if state.get("status") in {"succeeded", "awaiting_human_review"}:
        db.commit()
        return candidates
    if ai_review_enabled(job.stage_inputs) and (
        job.cancel_requested
        or job.status not in {ImportJobStatus.queued, ImportJobStatus.running}
        or job.current_stage != ImportJobStage.routing
    ):
        raise ImportStageSuperseded("ROUTING_ATTEMPT_STALE", "题目分流已不再适用", retryable=False)
    if state.get("status") == "running" and state.get("attempt_token") and not _lease_expired(state):
        db.commit()
        raise ImportStageSuperseded("ROUTING_IN_PROGRESS", "题目分流阶段仍在处理中", retryable=False)
    if job.cancel_requested:
        error = _error("ROUTING_CANCELLED", "题目分流阶段已取消", retryable=False)
        _mark_failed(db, job, error)
        db.commit()
        raise error
    if dict((job.stage_states or {}).get("embedding") or {}).get("status") != "succeeded":
        db.rollback()
        raise _error("EMBEDDING_OUTPUT_INCOMPLETE", "当前任务缺少已验证题目向量", retryable=False)
    manual_empty = bool(candidates) and all(manual_content_missing(c) for c in candidates)
    version = None if manual_empty else _embedding_version(job)
    policy = _policy_snapshot(db, job)
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["routing"] = {"status": "running", "progress": 0.0, "attempt_owner": attempt_owner(), "attempt_token": token, "attempt_expires_at": datetime.fromtimestamp(now.timestamp() + ATTEMPT_LEASE_SECONDS, tz=timezone.utc).isoformat(), "review_policy_version": policy.version, "started_at": now.isoformat(), "finished_at": None, "error": None}
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.routing
    job.error_code = None
    job.error_detail = None
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.routing_started", actor_role="system", import_job_id=job.id, paper_id=job.paper_id, embedding_version=version, review_policy_version=policy.version))
    db.commit()
    return _Attempt(job.id, token, version, policy)


def _publish(db: Session, attempt: _Attempt) -> list[QuestionCandidate]:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True, populate_existing=True)
    _assert_current(job, attempt)
    assert_recovery_current_sync(db, job)
    candidates = _candidates(db, attempt.job_id)
    mineru_gate = "recognition_review" in (job.stage_inputs or {}) or pipeline_version(job.stage_inputs) in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}
    automatic = automatic_review_enabled(job)
    ai_review = ai_review_enabled(job.stage_inputs)
    if mineru_gate:
        from app.services.questions.source_review import is_active_candidate

        candidates = [candidate for candidate in candidates if is_active_candidate(candidate)]
    # 恢复只重算本轮目标或中断前未路由的候选；统计、终审仍使用完整活动集。
    route_candidates = recovery_route_candidates(job, candidates)
    # 一次取出本 job 全部候选向量，避免循环内 N 次主键查询。
    embeddings_by_candidate = {
        row.candidate_id: row
        for row in db.scalars(
            select(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id.in_([c.id for c in route_candidates]),
                QuestionEmbedding.embedding_version == attempt.embedding_version,
            )
        ).all()
        if row.candidate_id is not None
    }
    # 命名空间可读性只校验一次；关闭重复判定时不执行 ANN 相似检索。
    if attempt.policy.duplicate_detection_enabled and any(not manual_content_missing(c) for c in route_candidates):
        assert_embedding_namespace_readable(db, attempt.embedding_version)
    question_cache: dict[uuid.UUID, Question] = {}
    defer_relations = job.job_type is not ImportJobType.initial_import
    pending_relations = []
    for candidate in route_candidates:
        # 识别完成后即可人工审核，迟到的分流不能撤销当前材料与内容的结论。
        if mineru_gate and (_has_current_human_decision(candidate) or valid_system_decision(candidate, job)):
            continue
        if manual_content_missing(candidate):
            # 原图仍在审核卡；空题不向量化、不制造题干、不自动批准。
            continue
        embedding = embeddings_by_candidate.get(candidate.id)
        if embedding is None:
            raise _error("CANDIDATE_EMBEDDING_MISSING", "候选题向量缺失", retryable=False)
        if attempt.policy.duplicate_detection_enabled:
            matches = _matches(
                db,
                embedding.embedding,
                attempt.embedding_version,
                question_cache=question_cache,
                skip_namespace_check=True,
            )
            duplicate = decide_duplicate(candidate, matches, policy=attempt.policy)
        else:
            duplicate = DuplicateDecision(kind="new")
        if mineru_gate:
            quality = None if ai_review or duplicate.kind in {"must_review", "duplicate"} else route_quality(candidate, attempt.policy)
            _kind, evidence = mineru_route_decision(duplicate, quality)
            if automatic:
                problem = automatic_candidate_problem(candidate, duplicate, quality, job=job)
                if problem is None:
                    try:
                        with db.begin_nested():
                            approve_automatically(
                                db, job, candidate, embedding_version=attempt.embedding_version,
                                policy_version=attempt.policy.version, duplicate=duplicate,
                            )
                    except (BusinessError, PublishingError) as exc:
                        # 旧规则保持原分流；新 AI 不能把包装后的存储/数据库故障当成单题疑问。
                        if ai_review and not _candidate_review_error(exc):
                            raise
                        problem = "source_requires_review"
                    else:
                        continue
                evidence["automatic_review"] = {"status": "needs_review", "reason": problem}
            publication = publish_candidate(
                db,
                candidate=candidate,
                paper_id=job.paper_id,
                job_id=job.id,
                kind="review_required",
                embedding_version=attempt.embedding_version,
                duplicate_evidence=evidence,
                review_policy_version=attempt.policy.version,
                link_relation=False,
            )
        elif duplicate.kind == "must_review":
            publication = publish_candidate(db, candidate=candidate, paper_id=job.paper_id, job_id=job.id, kind="review_required", embedding_version=attempt.embedding_version, duplicate_evidence={"reason": duplicate.reason}, review_policy_version=attempt.policy.version, link_relation=not defer_relations)
        elif duplicate.kind == "duplicate":
            publication = publish_candidate(db, candidate=candidate, paper_id=job.paper_id, job_id=job.id, kind="duplicate", embedding_version=attempt.embedding_version, duplicate_question_id=duplicate.question_id, duplicate_evidence=duplicate.evidence, review_policy_version=attempt.policy.version, link_relation=not defer_relations)
        else:
            decision = route_quality(candidate, attempt.policy)
            publication = publish_candidate(db, candidate=candidate, paper_id=job.paper_id, job_id=job.id, kind=decision.kind, embedding_version=attempt.embedding_version, review_policy_version=decision.review_policy_version, duplicate_evidence={"reason": decision.reason, **(duplicate.evidence or {})}, link_relation=not defer_relations)
        if defer_relations and publication.question_id is not None:
            pending_relations.append(
                {
                    "candidate_id": str(candidate.id),
                    "question_id": str(publication.question_id),
                }
            )
    now = datetime.now(timezone.utc)
    routing_counts = _routing_counts(candidates)
    states = dict(job.stage_states or {})
    state = dict(states["routing"])
    state.update(
        {
            "status": "succeeded",
            "progress": 1.0,
            "finished_at": now.isoformat(),
            **routing_counts,
            "error": None,
        }
    )
    states["routing"] = state
    outputs = dict(job.stage_outputs or {})
    routing_output = {
        **routing_counts,
        "review_policy_version": attempt.policy.version,
        "relations": pending_relations if defer_relations else None,
    }
    if mineru_gate:
        routing_output["relations"] = None
        routing_output["release"] = "pending_question_review"
        review_status = pending_question_review_status(outputs.get("question_review"))
        if review_status == "pending":
            outputs["question_review"] = {
                "status": "pending",
                "policy": AI_REVIEW_POLICY if ai_review else "manual-content-v1" if pipeline_version(job.stage_inputs) == PIPELINE_ZJW_QUESTION else "two-human-gates-v1",
            }
        job.status = ImportJobStatus.succeeded
    outputs["routing"] = routing_output
    job.stage_outputs = outputs
    job.stage_states = states
    if automatic:
        finalization = finalize_reviewed_import(db, job.id)
        if pending_question_review_status((job.stage_outputs or {}).get("question_review")) == "pending":
            automatic_count = sum(valid_system_decision(row, job) for row in candidates)
            pending_count = (
                finalization["pending"]
                if ai_review and finalization.get("status") == "awaiting"
                else routing_counts["review_required_count"]
            )
            reviewer = "AI " if ai_review else "系统规则"
            summary = f"{reviewer}已通过 {automatic_count} 题，{pending_count} 题需人工审核"
            outputs = dict(job.stage_outputs or {})
            outputs["question_review"] = {
                **dict(outputs.get("question_review") or {}),
                "status": "pending", "summary": summary,
                "automatic_count": automatic_count, "pending_count": pending_count,
            }
            states = dict(job.stage_states or {})
            states["question_review"] = {**outputs["question_review"], "finished_at": now.isoformat()}
            job.stage_outputs = outputs
            job.stage_states = states
    finish_recovery_pipeline(job)
    job.progress = max(job.progress or Decimal("0"), ROUTE_PROGRESS)
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.routing_succeeded",
            actor_role="system",
            import_job_id=job.id,
            paper_id=job.paper_id,
            embedding_version=attempt.embedding_version,
            review_policy_version=attempt.policy.version,
            evidence=routing_counts,
        )
    )
    if job.status is ImportJobStatus.succeeded:
        from app.services.imports.deletion import prune_superseded_failed_jobs_sync

        prune_superseded_failed_jobs_sync(db, paper_id=job.paper_id, keep_job_id=job.id)
    db.commit()
    return candidates


def _candidate_review_error(error: Exception) -> bool:
    """只有完整异常链均为候选材料校验错误时才转人工，不能吞掉包装后的基础设施错误。"""
    pending = [error]
    seen = set()
    candidate_codes = {
        ErrorCode.VALIDATION_ERROR, ErrorCode.RESOURCE_NOT_FOUND,
        ErrorCode.VERSION_CONFLICT, ErrorCode.DRAFT_NOT_PUBLISHABLE,
    }
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, BusinessError):
            if current.code not in candidate_codes:
                return False
        elif isinstance(current, ImportStageError):
            if current.retryable or current.code not in {"QUESTION_BUNDLE_INVALID", "UNSAFE_STORAGE_KEY"}:
                return False
        elif not isinstance(current, (PublishingError, KeyError, TypeError, ValueError, AttributeError)):
            # 包含 OSError、SQLAlchemyError、ImportError，以及未分类的运行异常。
            return False
        pending.extend(cause for cause in (current.__cause__, current.__context__) if cause is not None)
    return True


def _routing_counts(candidates: list[QuestionCandidate]) -> dict[str, int]:
    status_counts = Counter(candidate.status.value for candidate in candidates)
    return {
        "candidate_count": len(candidates),
        "review_required_count": status_counts["review_required"],
        "created_count": status_counts["approved"],
        "duplicate_count": status_counts["duplicate"],
    }


def _matches(
    db: Session,
    vector,
    version: str,
    *,
    question_cache: dict[uuid.UUID, Question] | None = None,
    skip_namespace_check: bool = False,
) -> list[DuplicateMatch]:
    similar = find_similar_questions(
        db,
        vector,
        embedding_version=version,
        skip_namespace_check=skip_namespace_check,
    )
    ids = [item.question_id for item in similar]
    cache = question_cache if question_cache is not None else {}
    missing_ids = [question_id for question_id in ids if question_id not in cache]
    if missing_ids:
        for question in db.scalars(select(Question).where(Question.id.in_(missing_ids))).all():
            cache[question.id] = question
    return [
        DuplicateMatch(item.question_id, 1 - item.distance, cache[item.question_id])
        for item in similar
        if item.question_id in cache
    ]


def _policy_snapshot(db: Session, job: ImportJob) -> ReviewPolicySnapshot:
    stored = (job.stage_inputs or {}).get("review_policy_snapshot")
    if isinstance(stored, dict):
        return ReviewPolicySnapshot.from_state(stored)
    raise _error("REVIEW_POLICY_MISSING", "任务缺少冻结审核策略，请显式按当前配置重新处理", retryable=False)


def _embedding_version(job: ImportJob) -> str:
    snapshot = (job.stage_inputs or {}).get("embedding_binding_snapshot")
    version = snapshot.get("embedding_version") if isinstance(snapshot, dict) else None
    if not isinstance(version, str) or not version:
        raise _error("EMBEDDING_SNAPSHOT_MISSING", "题目向量配置快照无效", retryable=False)
    return version


def _candidates(db: Session, job_id: uuid.UUID) -> list[QuestionCandidate]:
    # 审核和分流共用任务锁；锁内重读候选，不能沿用 claim 前的 ORM 缓存。
    return list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id).order_by(QuestionCandidate.source_order).execution_options(populate_existing=True)))


def _has_current_human_decision(candidate: QuestionCandidate) -> bool:
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    approval = evidence.get("human_approval")
    if not isinstance(approval, dict):
        return False
    actor = str(approval.get("actor_user_id") or "")
    return (
        approval.get("decision") in {"approve", "reject", "duplicate"}
        and actor not in {"", "system", "None"}
        and bool(evidence.get("bundle_hash"))
        and approval.get("bundle_hash") == evidence.get("bundle_hash")
        and bool(evidence.get("content_hash"))
        and approval.get("content_hash") == evidence.get("content_hash")
    )


def _assert_current(job: ImportJob | None, attempt: _Attempt) -> None:
    state = dict((job.stage_states or {}).get("routing") or {}) if job else {}
    if job is not None and ai_review_enabled(job.stage_inputs) and (
        state.get("attempt_token") != attempt.token
        or state.get("status") != "running"
        or job.cancel_requested
        or job.status != ImportJobStatus.running
        or job.current_stage != ImportJobStage.routing
    ):
        raise ImportStageSuperseded("ROUTING_ATTEMPT_STALE", "题目分流尝试已失效", retryable=False)
    if job is None or state.get("attempt_token") != attempt.token:
        raise _error("ROUTING_ATTEMPT_STALE", "题目分流尝试已失效")
    if job.cancel_requested:
        raise _error("ROUTING_CANCELLED", "题目分流阶段已取消", retryable=False)


def _fail_current(db: Session, attempt: _Attempt, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt.job_id, with_for_update=True, populate_existing=True)
    if job is None or dict((job.stage_states or {}).get("routing") or {}).get("attempt_token") != attempt.token:
        db.rollback()
        return
    _mark_failed(db, job, error)
    db.commit()


def _fail_claim(db: Session, job_id: uuid.UUID, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is not None:
        _mark_failed(db, job, error)
        db.commit()


def _mark_failed(db: Session, job: ImportJob, error: ImportStageError) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("routing") or {})
    cancelled = error.code == "ROUTING_CANCELLED"
    state.update({"status": "cancelled" if cancelled else "failed", "finished_at": now.isoformat(), "error": {"code": error.code, "message": error.safe_message, "retryable": error.retryable}})
    states["routing"] = state
    job.stage_states = states
    job.status = ImportJobStatus.cancelled if cancelled else ImportJobStatus.failed
    job.current_stage = ImportJobStage.routing
    job.finished_at = now
    job.error_code = error.code
    job.error_detail = {"message": error.safe_message, "retryable": error.retryable}


def _error(code: str, message: str, *, retryable: bool = True) -> ImportStageError:
    return ImportStageError(code, message, retryable=retryable)


def mineru_route_decision(duplicate, quality) -> tuple[str, dict]:
    """新版去重和质量结果只作为建议，不能决定发布。"""

    evidence: dict[str, object] = {"suggestion_only": True}
    if duplicate.kind == "duplicate":
        evidence.update(dict(duplicate.evidence or {}))
        evidence["reason"] = "duplicate_suggestion"
        if duplicate.question_id is not None:
            evidence["suggested_question_id"] = str(duplicate.question_id)
    elif duplicate.kind == "must_review":
        evidence.update(dict(duplicate.evidence or {}))
        evidence["reason"] = duplicate.reason or "must_review"
    else:
        evidence["reason"] = quality.reason if quality is not None else duplicate.kind
        if quality is not None:
            evidence["quality_kind"] = quality.kind
        if duplicate.evidence:
            evidence["similar_matches"] = duplicate.evidence.get("similar_matches")
    evidence["suggestion_only"] = True
    return "review_required", evidence


def pending_question_review_status(existing: object) -> str:
    """重复收尾不能把已经终审的新版改回待审。"""

    if isinstance(existing, dict) and existing.get("status") in {"finalized", "rejected"}:
        return existing["status"]
    return "pending"

