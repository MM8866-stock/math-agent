"""为候选题生成向量的可恢复导入阶段。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
import time
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.exc import SQLAlchemyError

from app.clients.embedding import EmbeddingClient, EmbeddingError
from app.models import (
    AuditEvent,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.imports.stages.mineru import _lease_expired
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.embedding_text import build_embedding_text
from app.services.questions.embeddings import (
    EmbeddingRepositoryError,
    ResolvedEmbeddingBinding,
    resolve_embedding_binding,
    upsert_candidate_embeddings,
)
from app.services.settings.binding_references import (
    guard_owner_write,
    invalidate_and_release_owner,
    acquire_snapshot_reference,
    check_reference,
    find_owner_reference,
    lock_import_job_scope,
    ReferenceHandle,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.utils.errors import BusinessError

ATTEMPT_LEASE_SECONDS = 300
EMBED_PROGRESS = Decimal("0.6500")


@dataclass(frozen=True)
class _CandidateSnapshot:
    id: uuid.UUID
    content: dict[str, object]


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    token: str
    candidates: tuple[_CandidateSnapshot, ...]
    binding: ResolvedEmbeddingBinding
    reference: ReferenceHandle


def run_embedding(
    db: Session,
    job_id: uuid.UUID,
    *,
    client_factory=None,
) -> list[QuestionCandidate]:
    try:
        claimed = _claim(db, job_id)
    except ImportStageError as error:
        if error.code not in {"EMBEDDING_IN_PROGRESS", "EMBEDDING_CANCELLED"}:
            _fail_claim(db, job_id, error)
        raise
    if isinstance(claimed, list):
        return claimed
    attempt = claimed
    try:
        factory = client_factory or _default_client
        client = factory(attempt.binding.client_config)
        texts = [build_embedding_text(candidate.content) for candidate in attempt.candidates]
        vectors = asyncio.run(
            client.embed(
                texts,
                cancel_requested=lambda: _cancel_requested(db, attempt),
                heartbeat=_throttled_lease_heartbeat(db, attempt),
            )
        )
        return _publish(db, attempt, vectors)
    except ImportStageError as error:
        _fail_if_current(db, attempt, error)
        raise
    except EmbeddingError as error:
        stage_error = _error(error.code, str(error), retryable=error.retryable)
        _fail_if_current(db, attempt, stage_error)
        raise stage_error from error
    except EmbeddingRepositoryError as error:
        stage_error = _error(error.code, str(error), retryable=error.retryable)
        _fail_if_current(db, attempt, stage_error)
        raise stage_error from error
    except Exception as exc:
        stage_error = _error("EMBEDDING_FAILED", "题目向量生成失败")
        _fail_if_current(db, attempt, stage_error)
        raise stage_error from exc


def _default_client(config):
    return EmbeddingClient(config=config, gateway=get_model_http_gateway())


def _with_reference_admission(db: Session, binding: ResolvedEmbeddingBinding, handle: ReferenceHandle) -> ResolvedEmbeddingBinding:
    previous = binding.client_config.admission_check
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)

    def check() -> None:
        if previous is not None:
            previous()
        try:
            with factory() as session:
                check_reference(session, handle.id, handle.execution_token)
        except BusinessError as exc:
            raise EmbeddingError(exc.code.value, "Embedding reference is no longer valid", retryable=False) from None
        except SQLAlchemyError:
            raise EmbeddingError("CONFIG_UNAVAILABLE", "Embedding reference is unavailable", retryable=True) from None

    return replace(binding, client_config=replace(binding.client_config, admission_check=check))


def _claim(db: Session, job_id: uuid.UUID) -> _Attempt | list[QuestionCandidate]:
    job = lock_import_job_scope(db, job_id)
    if job is None:
        db.rollback()
        raise _error("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    state = dict((job.stage_states or {}).get("embedding") or {})
    candidates = _candidate_rows(db, job.id)
    if state.get("status") == "succeeded" and _has_all_embeddings(db, candidates, state):
        db.commit()
        return candidates
    if state.get("status") == "running" and state.get("attempt_token") and not _lease_expired(state):
        db.commit()
        raise _error("EMBEDDING_IN_PROGRESS", "题目向量阶段仍在处理中")
    if job.cancel_requested:
        error = _error("EMBEDDING_CANCELLED", "题目向量阶段已取消", retryable=False)
        _mark_failed(db, job, error)
        db.commit()
        raise error
    if dict((job.stage_states or {}).get("splitting") or {}).get("status") != "succeeded":
        db.rollback()
        raise _error("SPLIT_OUTPUT_INCOMPLETE", "当前任务缺少已验证候选题", retryable=False)
    if not candidates:
        db.rollback()
        raise _error("EMBEDDING_INPUT_EMPTY", "当前任务没有可向量化的候选题", retryable=False)
    saved_snapshot = (job.stage_inputs or {}).get("embedding_binding_snapshot")
    if not isinstance(saved_snapshot, dict):
        db.rollback()
        raise _error("EMBEDDING_SNAPSHOT_MISSING", "题目向量配置快照无效", retryable=False)
    try:
        binding = resolve_embedding_binding(db, saved_snapshot=saved_snapshot)
        reference = find_owner_reference(
            db,
            owner_type="import_job",
            owner_id=job.id,
            binding_id=binding.snapshot.binding_id,
        )
        handle = (
            check_reference(db, reference.id, reference.execution_token)
            if reference is not None else acquire_snapshot_reference(
                db, snapshot=saved_snapshot, owner_type="import_job", owner_id=job.id,
            )
        )
        binding = _with_reference_admission(db, binding, handle)
    except BusinessError as exc:
        db.rollback()
        raise _error(exc.code.value, str(exc), retryable=False) from exc
    except EmbeddingRepositoryError as exc:
        db.rollback()
        raise _error(exc.code, str(exc), retryable=exc.retryable) from exc
    now = datetime.now(timezone.utc)
    token = str(uuid.uuid4())
    states = dict(job.stage_states or {})
    states["embedding"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_token": token,
        "attempt_expires_at": datetime.fromtimestamp(
            now.timestamp() + ATTEMPT_LEASE_SECONDS, tz=timezone.utc
        ).isoformat(),
        "binding_snapshot": binding.snapshot.to_stage_state(),
        "started_at": now.isoformat(),
        "finished_at": None,
        "error": None,
    }
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.embedding
    job.finished_at = None
    job.error_code = None
    job.error_detail = None
    _audit(db, job, "import.embedding_started", embedding_version=binding.snapshot.embedding_version)
    attempt = _Attempt(
        job_id=job.id,
        token=token,
        candidates=tuple(_candidate_snapshot(candidate) for candidate in candidates),
        binding=binding,
        reference=handle,
    )
    db.commit()
    return attempt


def _publish(
    db: Session,
    attempt: _Attempt,
    vectors: list[list[float]],
) -> list[QuestionCandidate]:
    if len(vectors) != len(attempt.candidates):
        raise _error("EMBEDDING_RESPONSE_INVALID", "题目向量数量与候选题不一致", retryable=False)
    job = _locked_job(db, attempt.job_id)
    _assert_current(job, attempt)
    try:
        guard_owner_write(
            db,
            owner_type="import_job",
            owner_id=attempt.job_id,
            execution_token=attempt.reference.execution_token,
            binding_id=attempt.reference.binding_id,
        )
    except BusinessError as exc:
        retryable = bool((exc.details or {}).get("retryable")) if exc.details else False
        raise _error(exc.code.value, str(exc), retryable=retryable) from exc
    candidates = _candidate_rows(db, attempt.job_id)
    if [candidate.id for candidate in candidates] != [candidate.id for candidate in attempt.candidates]:
        raise _error("EMBEDDING_CANDIDATES_CHANGED", "候选题在向量生成期间发生变化", retryable=False)
    upsert_candidate_embeddings(db, candidates, vectors, attempt.binding.snapshot)
    for candidate in candidates:
        candidate.embedding_status = "succeeded"
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states["embedding"])
    state.update(
        {
            "status": "succeeded",
            "progress": 1.0,
            "finished_at": now.isoformat(),
            "candidate_count": len(candidates),
            "error": None,
        }
    )
    states["embedding"] = state
    job.stage_states = states
    outputs = dict(job.stage_outputs or {})
    outputs["embedding"] = {
        "candidate_count": len(candidates),
        "embedding_version": attempt.binding.snapshot.embedding_version,
    }
    job.stage_outputs = outputs
    job.current_stage = ImportJobStage.deduplicating
    job.progress = max(job.progress or Decimal("0"), EMBED_PROGRESS)
    _audit(
        db,
        job,
        "import.embedding_succeeded",
        embedding_version=attempt.binding.snapshot.embedding_version,
        evidence={"candidate_count": len(candidates)},
    )
    db.commit()
    return candidates


def _candidate_rows(db: Session, job_id: uuid.UUID) -> list[QuestionCandidate]:
    return list(
        db.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        )
    )


def _candidate_snapshot(candidate: QuestionCandidate) -> _CandidateSnapshot:
    return _CandidateSnapshot(
        id=candidate.id,
        content={
            "question_type": candidate.question_type.value,
            "stem_text": candidate.stem_text,
            "options_json": candidate.options_json,
            "formulas": candidate.formulas,
        },
    )


def _has_all_embeddings(
    db: Session,
    candidates: list[QuestionCandidate],
    state: dict,
) -> bool:
    snapshot = state.get("binding_snapshot")
    if not isinstance(snapshot, dict):
        return False
    version = snapshot.get("embedding_version")
    if not isinstance(version, str):
        return False
    count = db.scalar(
        select(func.count(QuestionEmbedding.id)).where(
            QuestionEmbedding.candidate_id.in_([candidate.id for candidate in candidates]),
            QuestionEmbedding.embedding_version == version,
        )
    )
    return count == len(candidates)


def _assert_current(job: ImportJob | None, attempt: _Attempt) -> None:
    state = dict((job.stage_states or {}).get("embedding") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        raise _error("EMBEDDING_ATTEMPT_STALE", "题目向量尝试已失效")
    if job.cancel_requested:
        raise _error("EMBEDDING_CANCELLED", "题目向量阶段已取消", retryable=False)


def _throttled_lease_heartbeat(db: Session, attempt: _Attempt):
    """租约剩余不足一半时才真正续期写库。

    生命周期轮询每秒回调一次，而租约有 300 秒；逐秒 FOR UPDATE 重写
    stage_states 会把 ImportJob 行变成写热点并放大 WAL。attempt_token
    失效与取消由 _cancel_requested 的只读检查逐秒负责，节流续期不影响
    取消与接管的响应速度。
    """

    last_renewed = time.monotonic()

    def heartbeat() -> bool:
        nonlocal last_renewed
        if time.monotonic() - last_renewed < ATTEMPT_LEASE_SECONDS / 2:
            return True
        if not renew_embedding_lease(db, attempt):
            return False
        last_renewed = time.monotonic()
        return True

    return heartbeat


def renew_embedding_lease(db: Session, attempt: _Attempt) -> bool:
    job = _locked_job(db, attempt.job_id)
    state = dict((job.stage_states or {}).get("embedding") or {}) if job else {}
    if (
        job is None
        or job.cancel_requested
        or state.get("status") != "running"
        or state.get("attempt_token") != attempt.token
    ):
        db.rollback()
        return False
    now = datetime.now(timezone.utc)
    state["attempt_expires_at"] = datetime.fromtimestamp(
        now.timestamp() + ATTEMPT_LEASE_SECONDS, tz=timezone.utc
    ).isoformat()
    state["last_heartbeat_at"] = now.isoformat()
    states = dict(job.stage_states or {})
    states["embedding"] = state
    job.stage_states = states
    db.commit()
    return True


def _cancel_requested(db: Session, attempt: _Attempt) -> bool:
    row = db.execute(
        select(ImportJob.cancel_requested, ImportJob.stage_states).where(
            ImportJob.id == attempt.job_id
        )
    ).one_or_none()
    db.rollback()
    if row is None:
        return True
    state = dict((row.stage_states or {}).get("embedding") or {})
    return row.cancel_requested or state.get("attempt_token") != attempt.token


def _fail_if_current(db: Session, attempt: _Attempt, error: ImportStageError) -> None:
    db.rollback()
    job = _locked_job(db, attempt.job_id)
    state = dict((job.stage_states or {}).get("embedding") or {}) if job else {}
    if job is None or state.get("attempt_token") != attempt.token:
        db.rollback()
        return
    try:
        check_reference(db, attempt.reference.id, attempt.reference.execution_token)
    except BusinessError:
        db.rollback()
        return
    _mark_failed(db, job, error)
    db.commit()


def _fail_claim(db: Session, job_id: uuid.UUID, error: ImportStageError) -> None:
    db.rollback()
    job = _locked_job(db, job_id)
    if job is None:
        db.rollback()
        return
    _mark_failed(db, job, error)
    db.commit()


def _mark_failed(db: Session, job: ImportJob, error: ImportStageError) -> None:
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get("embedding") or {})
    cancelled = error.code == "EMBEDDING_CANCELLED"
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
    states["embedding"] = state
    job.stage_states = states
    job.status = ImportJobStatus.cancelled if cancelled else ImportJobStatus.failed
    job.current_stage = ImportJobStage.embedding
    job.finished_at = now
    job.error_code = error.code
    job.error_detail = {"message": error.safe_message, "retryable": error.retryable}
    if cancelled:
        invalidate_and_release_owner(
            db,
            owner_type="import_job",
            owner_id=job.id,
            reason="cancelled",
        )
    _audit(
        db,
        job,
        "import.embedding_cancelled" if cancelled else "import.embedding_failed",
        reason=error.code,
        embedding_version=_embedding_version(state),
        evidence={"retryable": error.retryable},
    )
    db.flush()


def _audit(
    db: Session,
    job: ImportJob,
    action: str,
    *,
    reason: str | None = None,
    embedding_version: str | None = None,
    evidence: dict | None = None,
) -> None:
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action=action,
            actor_role="system",
            reason=reason,
            evidence=evidence,
            import_job_id=job.id,
            paper_id=job.paper_id,
            embedding_version=embedding_version,
        )
    )


def _embedding_version(state: dict) -> str | None:
    snapshot = state.get("binding_snapshot")
    return snapshot.get("embedding_version") if isinstance(snapshot, dict) else None


def _locked_job(db: Session, job_id: uuid.UUID) -> ImportJob | None:
    return lock_import_job_scope(db, job_id)


def _error(code: str, message: str, *, retryable: bool = True) -> ImportStageError:
    return ImportStageError(code, message, retryable=retryable)
