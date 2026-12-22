"""为候选题生成向量的可恢复导入阶段。"""

from __future__ import annotations

from app.services.imports.worker_leases import attempt_owner

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import logging
import time
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.clients.embedding import EmbeddingClient, EmbeddingError, EMBEDDING_ENCODING_FORMAT
from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.models import (
    AuditEvent,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.embedding_snapshot import replace_embedding_binding_snapshot
from app.services.imports.ai_review_recovery import (
    assert_recovery_current_sync,
    recovery_pipeline_state,
    recovery_route_candidates,
)
from app.services.imports.recognition import REGION_PIPELINES, PIPELINE_ZJW_QUESTION, pipeline_version
from app.services.imports.stages.mineru import _lease_expired
from app.services.imports.status_contracts import TERMINAL_IMPORT_JOB_STATUSES
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    ImportStageFailureContext,
    ImportStageFailurePending,
    ImportStageFailurePersisted,
    ImportStageSuperseded,
)
from app.services.questions.embedding_text import build_embedding_text, embedding_content_hash
from app.services.questions.embeddings import (
    EmbeddingRepositoryError,
    ResolvedEmbeddingBinding,
    active_embedding_snapshot,
    resolve_embedding_binding,
    upsert_candidate_embeddings,
)
from app.services.questions.source_review import is_active_candidate, is_zjw_manual_candidate, manual_content_missing
from app.services.settings.binding_references import lock_import_job_scope
from app.services.settings.model_providers import get_model_http_gateway

ATTEMPT_LEASE_SECONDS = 300
EMBED_PROGRESS = Decimal("0.6500")
logger = logging.getLogger(__name__)
# 终态任务的产物已经定稿或被显式删除，迟到执行不能再改写。
# failed 不在其中：显式重试正是从 failed 重新进入本阶段。
_TERMINAL_JOB_STATUSES = TERMINAL_IMPORT_JOB_STATUSES - {ImportJobStatus.failed}


@dataclass(frozen=True)
class _CandidateSnapshot:
    id: uuid.UUID
    content_hash: str
    content: dict[str, object]


@dataclass(frozen=True)
class _Attempt:
    job_id: uuid.UUID
    token: str
    candidates: tuple[_CandidateSnapshot, ...]
    binding: ResolvedEmbeddingBinding
    owner: str | None = None


def run_embedding(
    db: Session,
    job_id: uuid.UUID,
    *,
    client_factory=None,
) -> list[QuestionCandidate]:
    """审核完成后领取向量阶段；同一输入的审核和向量尝试均可幂等恢复。"""
    from app.services.imports.ai_review import run_ai_review

    # 审核可能补全答案或解析，必须在冻结向量输入之前完成。审核阶段自行用短事务
    # 领取/保存；取消、重开或并发领取的 Superseded 不能降级为跳过审核继续向量化。
    # 无新策略标记的历史任务由审核入口原样跳过，不改变其既有执行语义。
    run_ai_review(db, job_id)
    try:
        claimed = _claim(db, job_id)
    except (ImportStageSuperseded, ImportStageFailurePersisted, ImportStageFailurePending):
        # 让位与已提交的失败都已由阶段决定；这里只释放本次会话，不重领任务写终态。
        db.rollback()
        raise
    if isinstance(claimed, list):
        return claimed
    attempt = claimed
    try:
        if not attempt.candidates:
            return _publish(db, attempt, [])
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
    except ImportStageSuperseded:
        db.rollback()
        raise
    except ImportStageError as error:
        raise _fail_if_current(db, attempt, error) from error
    except EmbeddingError as error:
        stage_error = ImportStageError(error.code, str(error), retryable=error.retryable)
        raise _fail_if_current(db, attempt, stage_error) from error
    except EmbeddingRepositoryError as error:
        stage_error = ImportStageError(error.code, str(error), retryable=error.retryable)
        raise _fail_if_current(db, attempt, stage_error) from error
    except Exception as exc:
        logger.exception(
            "embedding stage unexpected failure",
            extra={
                "import_job_id": str(job_id),
                "error_type": type(exc).__name__,
            },
        )
        stage_error = ImportStageError("EMBEDDING_FAILED", "题目向量生成失败")
        raise _fail_if_current(db, attempt, stage_error) from exc



def candidates_ready(job) -> bool:
    """候选题是否已就绪：旧流水线写在 splitting，先裁题流水线写在 extracting_questions。"""

    states = dict(job.stage_states or {})
    if pipeline_version(job.stage_inputs) in {*REGION_PIPELINES, PIPELINE_ZJW_QUESTION}:
        return dict(states.get("extracting_questions") or {}).get("status") == "succeeded"
    return dict(states.get("splitting") or {}).get("status") == "succeeded"

def _default_client(config):
    return EmbeddingClient(config=config, gateway=get_model_http_gateway())


def _region_review_reopened(job: ImportJob) -> bool:
    """重开裁剪是否已作废本阶段的输入。

    重开在同一个事务里撤销 ``stage_outputs["regions"]["bundles"]["active"]``，
    并把 ``extracting_questions`` 标成 superseded；两者都只在这段窗口内存在
    （重新确认与重新识别会分别恢复），可以安全地当作迟到领取的判据。
    ``applicable`` 之类的历史标记会留在阶段状态里，不能作为判据。
    """

    extract = dict((job.stage_states or {}).get("extracting_questions") or {})
    if extract.get("status") == "superseded":
        return True
    outputs = job.stage_outputs if isinstance(job.stage_outputs, dict) else {}
    regions = outputs.get("regions")
    bundles = regions.get("bundles") if isinstance(regions, dict) else None
    return isinstance(bundles, dict) and bundles.get("active") is False


def _claim(db: Session, job_id: uuid.UUID) -> _Attempt | list[QuestionCandidate]:
    job = _locked_embedding_job(db, job_id)
    if job is None:
        db.rollback()
        raise ImportStageError("IMPORT_JOB_NOT_FOUND", "导入任务不存在", retryable=False)
    ai_review_state = dict((job.stage_states or {}).get("ai_review") or {})
    if job.status is ImportJobStatus.failed and ai_review_state.get("status") == "failed":
        err = dict(ai_review_state.get("error") or {})
        db.commit()
        raise ImportStageFailurePersisted(
            str(err.get("code") or job.error_code or "AI_REVIEW_FAILED"),
            str(err.get("message") or "独立 AI 审核报错，任务已暂停"),
            retryable=bool(err.get("retryable", True)),
        )
    assert_recovery_current_sync(db, job, allow_cancel=True)
    state = dict((job.stage_states or {}).get("embedding") or {})
    recovery = recovery_pipeline_state(job)
    candidates = recovery_route_candidates(job, _candidate_rows(db, job.id))
    if state.get("status") == "running" and state.get("attempt_token") and not _lease_expired(state):
        db.rollback()
        raise ImportStageSuperseded("EMBEDDING_IN_PROGRESS", "题目向量阶段仍在处理中")
    # 调度器读取 current_stage 后会先提交再调用 runner，两者之间另一个 worker
    # 可能已经跑完整个任务，用户也可能重开裁剪（撤销确认材料、把本阶段标成
    # superseded）。显式重试会先把 current_stage 退回 embedding，所以阶段不是
    # embedding 就只可能是迟到的领取。持锁复核后只能放弃：既不回退状态，也不
    # 清除后续阶段产物，更不能被失败处理器标成失败。
    if (
        job.status in _TERMINAL_JOB_STATUSES
        or job.current_stage != ImportJobStage.embedding
        or _region_review_reopened(job)
    ):
        db.commit()
        raise ImportStageSuperseded(
            "EMBEDDING_STAGE_NOT_APPLICABLE",
            "题目向量阶段已完成或不再适用",
            retryable=False,
        )
    if job.cancel_requested:
        error = ImportStageError("EMBEDDING_CANCELLED", "题目向量阶段已取消", retryable=False)
        raise _fail_claim(db, job, error)
    if not candidates_ready(job):
        raise _fail_claim(
            db, job, ImportStageError("SPLIT_OUTPUT_INCOMPLETE", "当前任务缺少已验证候选题", retryable=False)
        )
    if not candidates:
        all_candidates = list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)))
        zjw_manual = bool(all_candidates) and all(is_zjw_manual_candidate(item) and manual_content_missing(item) for item in all_candidates)
        if recovery is not None or "recognition_review" in (job.stage_inputs or {}) or "reuse_policy" in (job.stage_inputs or {}) or zjw_manual:
            job.stage_states = {**(job.stage_states or {}), 'embedding': {'status': 'succeeded', 'candidate_count': 0, 'reason': 'awaiting_manual_content'}}
            job.current_stage = ImportJobStage.deduplicating
            db.commit()
            return []
        raise _fail_claim(
            db, job, ImportStageError("EMBEDDING_INPUT_EMPTY", "当前任务没有可向量化的候选题", retryable=False)
        )
    try:
        # 普通向量重试仍沿用原行为；显式审核恢复不得修改冻结输入，避免让已通过
        # 或已批准题的凭证失效，也不能顺便切换这轮向量命名空间。
        if recovery is not None:
            saved_snapshot = (job.stage_inputs or {}).get("embedding_binding_snapshot")
            if not isinstance(saved_snapshot, dict):
                raise EmbeddingRepositoryError("显式重审缺少冻结向量配置", code="EMBEDDING_SNAPSHOT_MISSING")
        else:
            snapshot = active_embedding_snapshot(db, for_update=True)
            saved_snapshot = snapshot.to_stage_state()
            # 绑定解析成功后才更新任务快照。绑定失败仍持有 job 行锁，不能靠回滚
            # 后重领来写失败，也不能顺带提交原本应回滚的下游作废。
        state = dict((job.stage_states or {}).get("embedding") or {})
        if (
            recovery is None
            and (job.stage_inputs or {}).get("embedding_binding_snapshot") == saved_snapshot
            and state.get("status") == "succeeded"
            and state.get("binding_snapshot") == saved_snapshot
            and _has_all_embeddings(db, candidates, state)
        ):
            if job.current_stage == ImportJobStage.embedding:
                job.current_stage = ImportJobStage.deduplicating
            db.commit()
            return candidates
        binding = resolve_embedding_binding(db, saved_snapshot=saved_snapshot)
        if recovery is not None:
            # 仅内容/冻结命名空间真实匹配时复用；AI 只补答案不改变向量正文则无需付费重算。
            candidates = _missing_recovery_embeddings(db, candidates, binding.snapshot)
    except EmbeddingRepositoryError as exc:
        error = ImportStageError(exc.code, str(exc), retryable=exc.retryable)
        raise _fail_claim(db, job, error) from exc
    claim_context = embedding_claim_failure_context(job)
    if recovery is None:
        replace_embedding_binding_snapshot(job, saved_snapshot)
    now = datetime.now(timezone.utc)
    token = str(uuid.uuid4())
    owner = attempt_owner()
    states = dict(job.stage_states or {})
    states["embedding"] = {
        "status": "running",
        "progress": 0.0,
        "attempt_owner": owner, "attempt_token": token,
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
    try:
        db.commit()
    except Exception as exc:
        _raise_pending_failure(db, claim_context, exc)
    return _Attempt(
        job_id=job.id,
        token=token,
        candidates=tuple(_candidate_snapshot(candidate) for candidate in candidates),
        binding=binding,
        owner=owner,
    )


def _publish(
    db: Session,
    attempt: _Attempt,
    vectors: list[list[float]],
) -> list[QuestionCandidate]:
    if len(vectors) != len(attempt.candidates):
        raise ImportStageError("EMBEDDING_RESPONSE_INVALID", "题目向量数量与候选题不一致", retryable=False)
    # 模型/向量调用已经结束，这里另起一个短事务：锁内复核尝试身份，再重新读取
    # 候选并逐题比对请求发出时记录的内容摘要。审核允许在请求飞行期间改题干，
    # 摘要不一致就说明这批向量属于旧正文，不能落库，也不能把候选标成 succeeded。
    db.rollback()
    job = _locked_embedding_job(db, attempt.job_id)
    _assert_current(job, attempt)
    assert_recovery_current_sync(db, job)
    candidates = _assert_candidates_match_attempt(
        recovery_route_candidates(job, _candidate_rows(db, attempt.job_id)), attempt.candidates
    )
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
    """当前活动候选：重开裁剪留下的历史 superseded 候选不进本批向量。

    重开裁剪会先把旧候选标成 superseded，再次识别再插入新的活动候选；把两批
    一起交给向量请求与写回复核，整批向量必然作废，重试也永远失败。
    """

    return [
        candidate
        for candidate in db.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        )
        if is_active_candidate(candidate) and not manual_content_missing(candidate)
    ]


def _candidate_snapshot(candidate: QuestionCandidate) -> _CandidateSnapshot:
    content = _vector_content(candidate)
    return _CandidateSnapshot(
        id=candidate.id,
        content_hash=embedding_content_hash(content),
        content=content,
    )


def _vector_content(candidate: QuestionCandidate) -> dict[str, object]:
    return {
        "question_type": candidate.question_type.value,
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
        "formulas": candidate.formulas,
    }


def _assert_candidates_match_attempt(
    candidates: list[QuestionCandidate],
    snapshots: tuple[_CandidateSnapshot, ...],
) -> list[QuestionCandidate]:
    """用锁内的当前活动候选复核请求发出时的快照，返回与请求同序的候选行。

    重开裁剪留下的历史 superseded 候选不在当前活动集合里：它们既不进本批请求，
    也不会阻止新候选的向量落库。只有请求里的候选自己变化才作废这批向量：正文
    摘要不符，或已不再活动。返回值与 ``snapshots`` 一一对应，向量才能按请求
    顺序落库。
    """

    by_id = {candidate.id: candidate for candidate in candidates}
    matched: list[QuestionCandidate] = []
    for snapshot in snapshots:
        candidate = by_id.get(snapshot.id)
        if candidate is None or not is_active_candidate(candidate):
            raise ImportStageError(
                "EMBEDDING_CANDIDATES_CHANGED",
                "候选题已不是当前有效结果",
                retryable=False,
            )
        # 题目正文变化后 content_hash 会指向新正文，旧向量不能再绑上去。
        if embedding_content_hash(_vector_content(candidate)) != snapshot.content_hash:
            raise ImportStageError(
                "EMBEDDING_CANDIDATES_CHANGED",
                "候选题正文在向量生成期间发生变化",
                retryable=False,
            )
        matched.append(candidate)
    return matched


def _missing_recovery_embeddings(db, candidates, snapshot) -> list[QuestionCandidate]:
    rows = list(db.scalars(select(QuestionEmbedding).where(
        QuestionEmbedding.candidate_id.in_([row.id for row in candidates]),
        QuestionEmbedding.embedding_version == snapshot.embedding_version,
    )).all())
    by_id = {row.candidate_id: row for row in rows}
    missing = []
    for candidate in candidates:
        row = by_id.get(candidate.id)
        if (row is None or row.content_hash != embedding_content_hash(_vector_content(candidate))
                or row.embedding_model != snapshot.model_name
                or row.embedding_dimension != EMBEDDING_DIMENSION
                or row.output_dtype != EMBEDDING_ENCODING_FORMAT):
            missing.append(candidate)
        elif candidate.embedding_status != "succeeded":
            candidate.embedding_status = "succeeded"
    return missing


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


def _attempt_matches(job, *, token: str, owner: str | None) -> bool:
    """纯身份判定；锁内写路径与只读取消轮询消费同一组条件。"""
    state = dict((job.stage_states or {}).get("embedding") or {}) if job is not None else {}
    return (
        job is not None
        and state.get("attempt_token") == token
        and state.get("attempt_owner") == owner
        and state.get("status") == "running"
        and job.status == ImportJobStatus.running
        and job.current_stage == ImportJobStage.embedding
        and not _region_review_reopened(job)
    )


def _assert_attempt_current(job: ImportJob | None, attempt: _Attempt) -> None:
    """在已经持有的 job 行锁内校验尝试身份及当前阶段，不写任何状态。"""
    if not _attempt_matches(job, token=attempt.token, owner=attempt.owner):
        raise ImportStageSuperseded("EMBEDDING_ATTEMPT_STALE", "题目向量尝试已失效")


def _assert_current(job: ImportJob | None, attempt: _Attempt) -> None:
    _assert_attempt_current(job, attempt)
    if job.cancel_requested:
        raise ImportStageError("EMBEDDING_CANCELLED", "题目向量阶段已取消", retryable=False)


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
    """行锁内核 token/owner/状态/阶段/来源；失权或取消不续写租约。"""
    job = _locked_embedding_job(db, attempt.job_id)
    try:
        _assert_attempt_current(job, attempt)
        assert_recovery_current_sync(db, job)
    except ImportStageSuperseded:
        db.rollback()
        return False
    if job.cancel_requested:
        db.rollback()
        return False
    state = dict(job.stage_states["embedding"])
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
        select(
            ImportJob.cancel_requested, ImportJob.status, ImportJob.current_stage,
            ImportJob.stage_states, ImportJob.stage_outputs,
        ).where(ImportJob.id == attempt.job_id)
    ).one_or_none()
    db.rollback()
    return (
        row is None
        or row.cancel_requested
        or not _attempt_matches(row, token=attempt.token, owner=attempt.owner)
    )


def _claim_failure_fingerprint(job: ImportJob) -> str:
    """冻结尚未领取的新尝试基线，不把 ORM 对象或可变 JSON 带过回滚。"""
    return canonical_hash({
        "status": job.status.value if job.status is not None else None,
        "current_stage": job.current_stage.value if job.current_stage is not None else None,
        "retry_count": job.retry_count,
        "progress": str(job.progress),
        "stage_inputs": job.stage_inputs or {},
        "stage_states": job.stage_states or {},
        "stage_outputs": job.stage_outputs or {},
        "error_code": job.error_code,
        "error_detail": job.error_detail,
    })


def embedding_claim_failure_context(job: ImportJob) -> ImportStageFailureContext:
    return ImportStageFailureContext(
        job_id=job.id,
        stage="embedding",
        claim_fingerprint=_claim_failure_fingerprint(job),
    )


def lock_embedding_failure_job(
    db: Session, context: ImportStageFailureContext
) -> ImportJob:
    """最终失败事务重新核权；在此返回之前调用方不得取消或写 unexpected。"""
    if context.stage != "embedding":
        raise ImportStageSuperseded("EMBEDDING_ATTEMPT_STALE", "题目向量尝试已失效")
    job = _locked_embedding_job(db, context.job_id)
    if context.claim_fingerprint is not None:
        current = (
            job is not None
            and context.attempt_token is None
            and context.attempt_owner is None
            and job.current_stage == ImportJobStage.embedding
            and job.status in {ImportJobStatus.queued, ImportJobStatus.running, ImportJobStatus.failed}
            and not _region_review_reopened(job)
            and _claim_failure_fingerprint(job) == context.claim_fingerprint
        )
    else:
        current = (
            isinstance(context.attempt_token, str)
            and bool(context.attempt_token)
            and _attempt_matches(job, token=context.attempt_token, owner=context.attempt_owner)
        )
    if not current:
        raise ImportStageSuperseded("EMBEDDING_ATTEMPT_STALE", "题目向量尝试已失效")
    assert_recovery_current_sync(
        db, job, allow_failed=context.claim_fingerprint is not None, allow_cancel=True,
    )
    return job


def cancel_embedding_if_requested(db: Session, job: ImportJob) -> bool:
    """调用方已经持锁并核权；保留向量取消分类、finished_at 和阶段审计。"""
    if not job.cancel_requested:
        return False
    _mark_failed(db, job, ImportStageError("EMBEDDING_CANCELLED", "题目向量阶段已取消", retryable=False))
    return True


def _raise_pending_failure(
    db: Session, context: ImportStageFailureContext, cause: Exception
) -> None:
    try:
        db.rollback()
    except Exception as rollback_error:
        # 回滚也失败时仍保留归属；最终事务不可退回无身份的通用写分支。
        raise ImportStageFailurePending(context, rollback_error) from cause
    raise ImportStageFailurePending(context, cause) from cause


def _fail_if_current(
    db: Session, attempt: _Attempt, error: ImportStageError
) -> ImportStageFailurePersisted:
    """未完成的失败事务带不可变身份上抛，成功 commit 才返回 persisted 类型。"""
    context = ImportStageFailureContext(
        job_id=attempt.job_id, stage="embedding",
        attempt_token=attempt.token, attempt_owner=attempt.owner,
    )
    try:
        db.rollback()
        job = _locked_embedding_job(db, attempt.job_id)
        _assert_attempt_current(job, attempt)
        assert_recovery_current_sync(db, job, allow_cancel=True)
        if job.cancel_requested:
            error = ImportStageError("EMBEDDING_CANCELLED", "题目向量阶段已取消", retryable=False)
        _mark_failed(db, job, error)
        db.commit()
    except ImportStageSuperseded as exc:
        try:
            db.rollback()
        except Exception as rollback_error:
            raise ImportStageFailurePending(context, rollback_error) from exc
        raise
    except Exception as exc:
        _raise_pending_failure(db, context, exc)
    return ImportStageFailurePersisted(error.code, error.safe_message, retryable=error.retryable)


def _fail_claim(
    db: Session, job: ImportJob, error: ImportStageError
) -> ImportStageFailurePersisted:
    """领取失败保留原锁；异常收尾冻结修改前基线后才释放事务。"""
    context = embedding_claim_failure_context(job)
    try:
        _mark_failed(db, job, error)
        db.commit()
    except Exception as exc:
        _raise_pending_failure(db, context, exc)
    return ImportStageFailurePersisted(error.code, error.safe_message, retryable=error.retryable)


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


def _locked_embedding_job(db: Session, job_id: uuid.UUID) -> ImportJob | None:
    """恢复短事务先锁冻结配置，再锁 job；调用方不得携带上一阶段的行锁。"""
    # run_ai_review 正常返回前已经提交，_publish 也先回滚：这里尚未持 job/paper。
    # 只读列探测不刷新或替换 stage_inputs，普通向量流程仍按原路径领取。
    with db.no_autoflush:
        scope = db.execute(select(ImportJob.stage_states, ImportJob.current_stage).where(
            ImportJob.id == job_id,
        )).one_or_none()
    if scope is not None and recovery_pipeline_state(scope) is not None:
        return lock_import_job_scope(db, job_id)
    job = _locked_job(db, job_id)
    if job is not None and recovery_pipeline_state(job) is not None:
        # 无 marker 的探测与 job 行锁之间可能刚提交显式重审。不能持 job 再
        # 补配置锁；先释放，再沿 purpose→binding→job→paper→candidate 重领。
        db.rollback()
        return lock_import_job_scope(db, job_id)
    return job


def _locked_job(db: Session, job_id: uuid.UUID) -> ImportJob | None:
    return db.scalar(
        select(ImportJob)
        .where(ImportJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
