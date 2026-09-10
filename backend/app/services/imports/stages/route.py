"""对候选题执行跨版本发布复核和质量分流。"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.clients.embedding import EmbeddingClient, EmbeddingError
from app.models import (
    AuditEvent,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    QuestionCandidate,
    ReviewPolicy,
)
from app.services.imports.stages.mineru import _lease_expired
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.embeddings import (
    EmbeddingRepositoryError,
    active_embedding_snapshot,
    resolve_embedding_binding,
)
from app.services.questions.publication import publish_candidate_with_retries
from app.services.questions.quality_router import ReviewPolicySnapshot
from app.services.settings.model_providers import get_model_http_gateway

ATTEMPT_LEASE_SECONDS = 300
ROUTE_PROGRESS = Decimal("0.8000")


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    token: str
    embedding_version: str
    policy: ReviewPolicySnapshot


def run_route(db: Session, job_id: uuid.UUID) -> list[QuestionCandidate]:
    try:
        claimed = _claim(db, job_id)
    except ImportStageError as error:
        if error.code not in {"ROUTING_IN_PROGRESS", "ROUTING_CANCELLED"}:
            _fail_claim(db, job_id, error)
        raise
    if isinstance(claimed, list):
        return claimed
    try:
        return _publish(db, claimed)
    except ImportStageError as error:
        _fail_current(db, claimed, error)
        raise
    except EmbeddingRepositoryError as exc:
        error = _error(exc.code, str(exc), retryable=exc.retryable)
        _fail_current(db, claimed, error)
        raise error from exc
    except EmbeddingError as exc:
        error = _error(exc.code, str(exc), retryable=exc.retryable)
        _fail_current(db, claimed, error)
        raise error from exc
    except Exception as exc:
        error = _error("ROUTING_FAILED", "题目去重与质量分流失败")
        _fail_current(db, claimed, error)
        raise error from exc


def _claim(db: Session, job_id: uuid.UUID) -> _Attempt | list[QuestionCandidate]:
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is None:
        db.rollback()
        raise _error("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    state = dict((job.stage_states or {}).get("routing") or {})
    candidates = _candidates(db, job.id)
    if state.get("status") == "succeeded":
        db.commit()
        return candidates
    if (
        state.get("status") == "running"
        and state.get("attempt_token")
        and not _lease_expired(state)
    ):
        db.commit()
        raise _error("ROUTING_IN_PROGRESS", "题目分流阶段仍在处理中")
    if job.cancel_requested:
        error = _error("ROUTING_CANCELLED", "题目分流阶段已取消", retryable=False)
        _mark_failed(db, job, error)
        db.commit()
        raise error
    if dict((job.stage_states or {}).get("embedding") or {}).get("status") != "succeeded":
        db.rollback()
        raise _error(
            "EMBEDDING_OUTPUT_INCOMPLETE",
            "当前任务缺少已验证题目向量",
            retryable=False,
        )
    version = _embedding_version(job)
    policy = _policy_snapshot(db, job)
    token = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    states["routing"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_token": token,
        "attempt_expires_at": datetime.fromtimestamp(
            now.timestamp() + ATTEMPT_LEASE_SECONDS,
            tz=timezone.utc,
        ).isoformat(),
        "review_policy_version": policy.version,
        "started_at": now.isoformat(),
        "finished_at": None,
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.routing
    job.error_code = None
    job.error_detail = None
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.routing_started",
            actor_role="system",
            import_job_id=job.id,
            paper_id=job.paper_id,
            embedding_version=version,
            review_policy_version=policy.version,
        )
    )
    db.commit()
    return _Attempt(job.id, token, version, policy)


def _publish(db: Session, attempt: _Attempt) -> list[QuestionCandidate]:
    """Publish one candidate per short transaction.

    P0/P1/P2 is delegated to ``publish_candidate_with_retries``. This keeps
    provider calls outside both the import-job lock and the final publication
    lock, while earlier successful candidates remain independently idempotent.
    """

    job = _current_job(db, attempt)
    candidate_ids = [candidate.id for candidate in _candidates(db, job.id)]
    defer_relations = job.job_type is not ImportJobType.initial_import
    db.commit()

    vectorizer = _current_embedding_vectorizer(db)
    pending_relations: list[dict[str, str]] = []
    for candidate_id in candidate_ids:
        _assert_attempt_current(db, attempt)
        publication = publish_candidate_with_retries(
            db,
            candidate_id,
            vectorizer=vectorizer,
            link_relation=not defer_relations,
        )
        db.commit()
        if defer_relations and publication.question_id is not None:
            pending_relations.append(
                {
                    "candidate_id": str(candidate_id),
                    "question_id": str(publication.question_id),
                }
            )

    job = _current_job(db, attempt)
    candidates = _candidates(db, attempt.job_id)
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
    job.stage_states = states
    outputs = dict(job.stage_outputs or {})
    outputs["routing"] = {
        **routing_counts,
        "review_policy_version": attempt.policy.version,
        "relations": pending_relations if defer_relations else None,
    }
    job.stage_outputs = outputs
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
    db.commit()
    return candidates


def _current_embedding_vectorizer(
    db: Session,
) -> Callable[[str], list[float]]:
    """Resolve the active binding afresh for every publication preparation.

    A route can span a binding switch. Reusing a client created for an earlier
    candidate would let P1 generate a vector with the old provider revision
    while P0 has already selected the new namespace. The subsequent commit
    does reject many such races, but resolving per call makes the P1 input
    itself match its current selection and keeps retry work bounded.
    """

    def vectorize(text: str) -> list[float]:
        bind = db.get_bind()
        factory = sessionmaker(
            bind=getattr(bind, "engine", bind),
            expire_on_commit=False,
        )
        with factory() as resolve_session:
            try:
                snapshot = active_embedding_snapshot(resolve_session)
                resolved = resolve_embedding_binding(
                    resolve_session,
                    saved_snapshot=snapshot.to_stage_state(),
                )
            finally:
                resolve_session.rollback()
        client = EmbeddingClient(
            config=resolved.client_config,
            gateway=get_model_http_gateway(),
        )
        return asyncio.run(client.embed([text]))[0]

    return vectorize


def _current_job(db: Session, attempt: _Attempt) -> ImportJob:
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    _assert_current(job, attempt)
    return job


def _assert_attempt_current(db: Session, attempt: _Attempt) -> None:
    job = _current_job(db, attempt)
    del job
    db.commit()


def _routing_counts(candidates: list[QuestionCandidate]) -> dict[str, int]:
    status_counts = Counter(candidate.status.value for candidate in candidates)
    return {
        "candidate_count": len(candidates),
        "review_required_count": status_counts["review_required"],
        "created_count": status_counts["approved"],
        "duplicate_count": status_counts["duplicate"],
    }


def _policy_snapshot(db: Session, job: ImportJob) -> ReviewPolicySnapshot:
    stored = (job.stage_inputs or {}).get("review_policy_snapshot")
    if isinstance(stored, dict):
        return ReviewPolicySnapshot.from_state(stored)
    policy = db.scalar(
        select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True)).with_for_update()
    )
    if policy is None:
        raise _error("REVIEW_POLICY_MISSING", "当前审核策略不可用", retryable=False)
    snapshot = ReviewPolicySnapshot.from_policy(policy)
    inputs = dict(job.stage_inputs or {})
    inputs["review_policy_snapshot"] = snapshot.to_state()
    job.stage_inputs = inputs
    return snapshot


def _embedding_version(job: ImportJob) -> str:
    snapshot = (job.stage_inputs or {}).get("embedding_binding_snapshot")
    version = snapshot.get("embedding_version") if isinstance(snapshot, dict) else None
    if not isinstance(version, str) or not version:
        raise _error("EMBEDDING_SNAPSHOT_MISSING", "题目向量配置快照无效", retryable=False)
    return version


def _candidates(db: Session, job_id: uuid.UUID) -> list[QuestionCandidate]:
    return list(
        db.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        )
    )


def _assert_current(job: ImportJob | None, attempt: _Attempt) -> None:
    state = dict((job.stage_states or {}).get("routing") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        raise _error("ROUTING_ATTEMPT_STALE", "题目分流尝试已失效")
    if job.cancel_requested:
        raise _error("ROUTING_CANCELLED", "题目分流阶段已取消", retryable=False)


def _fail_current(db: Session, attempt: _Attempt, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, attempt.job_id, with_for_update=True)
    if (
        job is None
        or dict((job.stage_states or {}).get("routing") or {}).get("attempt_token")
        != attempt.token
    ):
        db.rollback()
        return
    _mark_failed(db, job, error)
    db.commit()


def _fail_claim(db: Session, job_id: uuid.UUID, error: ImportStageError) -> None:
    db.rollback()
    job = db.get(ImportJob, job_id, with_for_update=True)
    if job is not None:
        _mark_failed(db, job, error)
        db.commit()


def _mark_failed(db: Session, job: ImportJob, error: ImportStageError) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("routing") or {})
    cancelled = error.code == "ROUTING_CANCELLED"
    state.update(
        {
            "status": "cancelled" if cancelled else "failed",
            "finished_at": now.isoformat(),
            "error": {
                "code": error.code,
                "message": error.safe_message,
                "retryable": error.retryable,
            },
        }
    )
    states["routing"] = state
    job.stage_states = states
    job.status = ImportJobStatus.cancelled if cancelled else ImportJobStatus.failed
    job.current_stage = ImportJobStage.routing
    job.finished_at = now
    job.error_code = error.code
    job.error_detail = {"message": error.safe_message, "retryable": error.retryable}


def _error(code: str, message: str, *, retryable: bool = True) -> ImportStageError:
    return ImportStageError(code, message, retryable=retryable)
