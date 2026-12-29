"""显式技术失败重审：持久操作准入、真实候选计数与原管线恢复保护。"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import uuid

from sqlalchemy import func, select

from app.models import (
    AuditEvent, ImportBatchItem, ImportBatchItemStatus, ImportJob, ImportJobStage, ImportJobStatus,
    ImportJobType, Paper, PaperQuestion, QuestionCandidate,
)
from app.services.imports.ai_review_config import ai_review_enabled
from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.control import _assert_control_permission
from app.services.imports.recognition import retired_recognition_error
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import trace_context

RECOVERY_STATE = "ai_review_recovery"
_DOWNSTREAM = {ImportJobStage.embedding, ImportJobStage.deduplicating, ImportJobStage.routing}
_TERMINAL = {ImportJobStatus.succeeded, ImportJobStatus.failed}


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def recovery_pipeline_state(job) -> dict | None:
    """审核 succeeded 后仍保留本轮范围，直到原管线 routing 真正收尾。"""
    marker = _mapping(_mapping(job.stage_states).get(RECOVERY_STATE))
    if (marker.get("operation_id") and marker.get("status") in {"pending", "running", "succeeded"}
            and not marker.get("pipeline_finished_at") and job.current_stage in _DOWNSTREAM):
        return marker
    return None


def recovery_candidate_ids(job) -> frozenset[uuid.UUID]:
    marker = recovery_pipeline_state(job)
    if marker is None:
        return frozenset()
    try:
        return frozenset(uuid.UUID(value) for value in marker["candidate_ids"])
    except (KeyError, TypeError, ValueError, AttributeError):
        return frozenset()


def recovery_candidate_protected(candidate) -> bool:
    # 函数内导入：AI 执行器也调用本模块 guard，避免模块加载时循环依赖。
    from app.services.imports.ai_review import _write_protected

    return _write_protected(candidate)


def recovery_route_candidates(job, candidates) -> list:
    """已路由的非目标不重写；中断管线仅补未路由且未受保护的候选。"""
    if recovery_pipeline_state(job) is None:
        return candidates
    selected = recovery_candidate_ids(job)
    return [row for row in candidates if not recovery_candidate_protected(row)
            and (row.id in selected or row.duplicate_evidence is None)]


def _latest_job_id(db, job):
    return db.scalar(select(ImportJob.id).where(ImportJob.paper_id == job.paper_id)
                     .order_by(ImportJob.created_at.desc(), ImportJob.id.desc()).limit(1))


def _manifest_items(db, job):
    if job.job_type != ImportJobType.initial_import or job.batch_id is None:
        return []
    return list(db.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == job.batch_id)).all())


def _current_manifest_item(job, items):
    if not items:
        return None
    return next((item for item in items if item.job_id == job.id and item.paper_id == job.paper_id
                 and item.status in {ImportBatchItemStatus.failed, ImportBatchItemStatus.awaiting_review}), None)


def _review_finalized(job) -> bool:
    for document in (job.stage_states, job.stage_outputs):
        review = _mapping(_mapping(document).get("question_review"))
        # 部分登记且还有遗留题时，遗留题仍可重审；已登记的题由候选筛选排除。
        if review.get("status") in {"finalized", "rejected"} or (
            review.get("current_result_replaced") and not review.get("held_count")
        ):
            return True
    return False


def _can_recover(job, paper, latest_id, items) -> bool:
    if (job.status not in _TERMINAL or job.cancel_requested or latest_id != job.id
            or job.current_stage not in _DOWNSTREAM or _review_finalized(job)
            or retired_recognition_error(job.stage_inputs)
            or _mapping(_mapping(job.stage_states).get("extracting_questions")).get("status") != "succeeded"
            or (items and _current_manifest_item(job, items) is None)):
        return False
    marker = _mapping(_mapping(job.stage_states).get(RECOVERY_STATE))
    if marker.get("status") in {"pending", "running"} or (marker.get("mode") == "current_model_review_only"
            and not marker.get("pipeline_finished_at")):
        return False
    if any(_mapping(_mapping(job.stage_states).get(stage)).get("status") == "running"
           for stage in ("ai_review", "embedding", "routing")):
        return False
    # 当前正式结果若比本任务更新，latest 判据已经拒绝；旧结果指针不阻碍新待审结果。
    if paper is None:
        return False
    try:
        return ai_review_enabled(job.stage_inputs)
    except (BusinessError, TypeError, ValueError):
        return False


def _eligible_candidates(db, job, *, lock: bool = False, current_model: bool = False) -> list[QuestionCandidate]:
    from app.services.imports.ai_review import _material_pointer, is_ai_review_retryable

    statement = (select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)
                 .order_by(QuestionCandidate.source_order, QuestionCandidate.id)
                 .execution_options(populate_existing=True))
    if lock:
        statement = statement.with_for_update()
    candidates = list(db.scalars(statement).all())
    linked_ids = set(db.scalars(select(PaperQuestion.candidate_id).where(
        PaperQuestion.candidate_id.in_([row.id for row in candidates]),
    )).all()) if candidates else set()
    return [row for row in candidates if row.id not in linked_ids
            and is_ai_review_retryable(row, job, current_model=current_model) and _material_pointer(row, job) is not None]


async def ai_review_retryable_counts(db, rows, *, identity) -> dict[uuid.UUID, int]:
    """详情/列表共用与提交一致的权限、任务和候选真值，不读 failed_count。"""
    counts = {}
    for job, paper in rows:
        counts[job.id] = 0
        if job.status not in _TERMINAL:
            continue
        try:
            await _assert_control_permission(db, job, identity)
        except BusinessError as exc:
            if exc.code == ErrorCode.PERMISSION_DENIED:
                continue
            raise
        def count(sync):
            if not _can_recover(job, paper, _latest_job_id(sync, job), _manifest_items(sync, job)):
                return 0
            return len(_eligible_candidates(sync, job))
        counts[job.id] = await db.run_sync(count)
    return counts


async def can_retry_candidate_ai_review(
    db,
    candidate,
    job,
    *,
    identity,
    paper=None,
    linked: bool | None = None,
) -> bool:
    """单题审核页重审按钮准入：零额外查询短路常态候选，仅在存在未触碰技术故障时核验权限与任务状态。"""
    if job is None or job.status not in _TERMINAL:
        return False
    from app.services.imports.ai_review import _material_pointer, is_ai_review_retryable

    if not (
        is_ai_review_retryable(candidate, job)
        or is_ai_review_retryable(candidate, job, current_model=True)
    ):
        return False
    try:
        await _assert_control_permission(db, job, identity)
    except BusinessError as exc:
        if exc.code == ErrorCode.PERMISSION_DENIED:
            return False
        raise

    def _check(sync):
        if linked is True or _material_pointer(candidate, job) is None:
            return False
        target_paper = paper if paper is not None else sync.get(Paper, job.paper_id)
        if not _can_recover(job, target_paper, _latest_job_id(sync, job), _manifest_items(sync, job)):
            return False
        if linked is None:
            is_linked = sync.scalar(
                select(PaperQuestion.candidate_id).where(PaperQuestion.candidate_id == candidate.id).limit(1)
            ) is not None
            if is_linked:
                return False
        return True

    return await db.run_sync(_check)


def assert_recrop_handoff_current_sync(db, job, *, allow_cancel: bool = False, lock: bool = True) -> None:
    """重裁续跑在每次写回持 job→paper 锁核验来源，不改变普通识别流程。"""
    marker = _mapping(_mapping(job.stage_states).get(RECOVERY_STATE))
    handoff = _mapping(marker.get("recrop_handoff"))
    if marker.get("mode") != "current_model_review_only" or handoff.get("status") != "active":
        return
    paper = db.get(Paper, job.paper_id, with_for_update=lock, populate_existing=True)
    items = _manifest_items(db, job)
    item = _current_manifest_item(job, items)
    actual_result = str(paper.current_result_job_id) if paper and paper.current_result_job_id else None
    if (paper is None or (job.cancel_requested and not allow_cancel) or _latest_job_id(db, job) != job.id
            or actual_result != handoff.get("paper_result_job_id")
            or canonical_hash(job.stage_inputs) != handoff.get("input_fingerprint")
            or (items and (item is None or str(item.id) != handoff.get("manifest_item_id")
                           or handoff.get("manifest_item_id") != marker.get("manifest_item_id")))):
        raise ImportStageSuperseded("AI_REVIEW_RECROP_STALE", "重裁任务或来源已变化", retryable=False)


def assert_recovery_current_sync(
    db, job, *, allow_failed: bool = False, allow_cancel: bool = False, lock: bool = True
) -> None:
    """调用方持 job 锁（只读投影显式传 lock=False）；失败续跑仅在同事务中验证，不刷新 operation 或预算。"""
    # 仅已核权的取消收尾允许取消标记；来源和候选校验仍全部执行。
    assert_recrop_handoff_current_sync(db, job, allow_cancel=allow_cancel, lock=lock)
    marker = recovery_pipeline_state(job)
    if marker is None:
        return
    paper = db.get(Paper, job.paper_id, with_for_update=lock, populate_existing=True)
    items = _manifest_items(db, job)
    item = _current_manifest_item(job, items)
    expected_result = marker.get("paper_result_job_id")
    actual_result = str(paper.current_result_job_id) if paper and paper.current_result_job_id else None
    valid_ids = recovery_candidate_ids(job)
    statuses = {ImportJobStatus.queued, ImportJobStatus.running}
    if allow_failed:
        statuses.add(ImportJobStatus.failed)
    if (paper is None or (job.cancel_requested and not allow_cancel)
            or job.status not in statuses
            or _latest_job_id(db, job) != job.id or _review_finalized(job)
            or actual_result != expected_result
            or canonical_hash(job.stage_inputs) != marker.get("input_fingerprint")
            or not valid_ids or len(valid_ids) != len(marker.get("candidate_ids", []))
            or (items and (item is None or str(item.id) != marker.get("manifest_item_id")))):
        raise ImportStageSuperseded("AI_REVIEW_RECOVERY_STALE", "重审任务、来源或当前试卷结果已变更", retryable=False)
    actual_ids = set(db.scalars(select(QuestionCandidate.id).where(
        QuestionCandidate.import_job_id == job.id, QuestionCandidate.id.in_(valid_ids),
    )).all())
    if actual_ids != valid_ids:
        raise ImportStageSuperseded("AI_REVIEW_RECOVERY_STALE", "重审目标已不属于当前导入任务", retryable=False)


def finish_recrop_handoff(job) -> None:
    states = deepcopy(job.stage_states or {})
    marker = _mapping(states.get(RECOVERY_STATE))
    handoff = _mapping(marker.get("recrop_handoff"))
    if handoff.get("status") == "active":
        handoff.update(status="finished", finished_at=datetime.now(timezone.utc).isoformat())
        marker["recrop_handoff"] = handoff
        states[RECOVERY_STATE] = marker
        job.stage_states = states


def finish_recovery_pipeline(job) -> None:
    marker = recovery_pipeline_state(job)
    if marker is not None:
        job.stage_states = {**job.stage_states, RECOVERY_STATE: {
            **marker, "pipeline_finished_at": datetime.now(timezone.utc).isoformat(),
        }}


def handoff_review_only_for_recrop(db, job, identity) -> None:
    """持 job 锁撤销重审并交给显式重裁；不恢复原状态或改变候选。"""
    states = deepcopy(job.stage_states or {})
    marker = _mapping(states.get(RECOVERY_STATE))
    if marker.get("mode") != "current_model_review_only" or not marker.get("operation_id"):
        return
    paper = db.get(Paper, job.paper_id, with_for_update=True, populate_existing=True)
    items = _manifest_items(db, job)
    item = _current_manifest_item(job, items)
    if (paper is None or _latest_job_id(db, job) != job.id
            or (items and (item is None or str(item.id) != marker.get("manifest_item_id")))):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "重裁来源已变化，请刷新后重新处理")
    now = datetime.now(timezone.utc).isoformat()
    active = marker.get("status") in {"pending", "running"} and not marker.get("pipeline_finished_at")
    if active:
        marker.update(status="failed", finished_at=now, pipeline_finished_at=now,
                      stop_reason="region_review_reopened")
    marker["recrop_handoff"] = {
        "status": "active", "manifest_item_id": marker.get("manifest_item_id"), "started_at": now,
        "paper_result_job_id": str(paper.current_result_job_id) if paper.current_result_job_id else None,
        "input_fingerprint": canonical_hash(job.stage_inputs),
    }
    states[RECOVERY_STATE] = marker
    job.stage_states = states
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id,
                      action="import.ai_review_current_model_recovery_recrop_handoff",
                      actor_user_id=identity.user_id, actor_role=identity.role.value,
                      import_job_id=job.id, paper_id=job.paper_id, reason="region_review_reopened",
                      evidence={"operation_id": marker.get("operation_id"), "stopped_active_recovery": active}))


def stop_review_only_for_finalization(job) -> None:
    """人工定稿持 job 锁，原子废止重审；由调用方提交定稿和审计。"""
    from sqlalchemy.orm import object_session

    states = deepcopy(job.stage_states or {})
    marker = _mapping(states.get(RECOVERY_STATE))
    original = marker["original_job"]
    job.status = ImportJobStatus(original["status"])
    job.current_stage = ImportJobStage(original["current_stage"])
    job.progress = Decimal(original["progress"]) if original["progress"] is not None else None
    job.finished_at = datetime.fromisoformat(original["finished_at"]) if original["finished_at"] else None
    job.error_code, job.error_detail = original["error_code"], deepcopy(original["error_detail"])
    job.celery_task_id = original["celery_task_id"]
    now = datetime.now(timezone.utc).isoformat()
    marker.update(status="failed", finished_at=now, pipeline_finished_at=now, stop_reason="human_finalized")
    review = _mapping(states.get("ai_review"))
    if review.get("status") in {"pending", "running"}:
        states["ai_review"] = {**review, "status": "failed", "attempt_token": None,
                               "attempt_owner": None, "attempt_executor": None, "attempt_expires_at": None}
    states[RECOVERY_STATE] = marker
    job.stage_states = states
    object_session(job).add(AuditEvent(
        entity_type="import_job", entity_id=job.id,
        action="import.ai_review_current_model_recovery_stopped", actor_role="system",
        import_job_id=job.id, paper_id=job.paper_id, reason="human_finalized",
        evidence={"operation_id": marker["operation_id"]},
    ))


def stop_review_only(db, job_id, operation_id: str, *, reason: str, invalid_only: bool = False) -> None:
    """仅在本操作仍持有 job 时安全结束；不覆盖后继任务及人工状态。"""
    db.rollback()
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    marker = deepcopy(_mapping(_mapping(job.stage_states).get(RECOVERY_STATE))) if job else {}
    if (job is None or marker.get("mode") != "current_model_review_only"
            or marker.get("operation_id") != operation_id or marker.get("status") not in {"pending", "running"}
            or job.status not in {ImportJobStatus.queued, ImportJobStatus.running}):
        db.rollback()
        return
    if invalid_only:
        try:
            assert_recovery_current_sync(db, job)
        except ImportStageSuperseded:
            pass
        else:
            db.rollback()
            return
    elif _mapping(_mapping(job.stage_states).get("ai_review")).get("status") == "running":
        # 不能因另一个重复投递的异常而终止存活执行者。
        db.rollback()
        return
    original = marker["original_job"]
    job.status = ImportJobStatus(original["status"])
    job.current_stage = ImportJobStage(original["current_stage"])
    job.progress = Decimal(original["progress"]) if original["progress"] is not None else None
    job.finished_at = datetime.fromisoformat(original["finished_at"]) if original["finished_at"] else None
    job.error_code, job.error_detail = original["error_code"], deepcopy(original["error_detail"])
    job.celery_task_id = original["celery_task_id"]
    job.cancel_requested = False
    now = datetime.now(timezone.utc).isoformat()
    marker.update(status="failed", finished_at=now, pipeline_finished_at=now, stop_reason=reason)
    states = deepcopy(job.stage_states or {})
    review = _mapping(states.get("ai_review"))
    if review.get("status") in {"pending", "running"}:
        states["ai_review"] = {**review, "status": "failed", "attempt_token": None,
                               "attempt_owner": None, "attempt_executor": None, "attempt_expires_at": None}
    states[RECOVERY_STATE] = marker
    job.stage_states = states
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id,
                      action="import.ai_review_current_model_recovery_stopped", actor_role="system",
                      import_job_id=job.id, paper_id=job.paper_id,
                      reason=reason, evidence={"operation_id": operation_id}))
    db.commit()


async def _freeze_recovery_binding(db, review_pipeline: str) -> dict:
    """显式重审时只扩展 PDF 初审总时限，保留流式空闲保护和原任务快照。"""
    from app.services.imports.ai_review_config import REVIEW_PURPOSE, _validate_binding
    from app.services.imports.recognition import PIPELINE_MINERU_REGION, _freeze_binding

    binding = await _freeze_binding(db, REVIEW_PURPOSE, images=True, review_pipeline=review_pipeline)
    _validate_binding(binding)
    if review_pipeline == PIPELINE_MINERU_REGION:
        # 长图文响应在 300 秒仍可能持续输出。新操作在计算指纹前冻结完整响应预算。
        params = binding["request_parameters"]
        params["timeout_seconds"] = max(params["timeout_seconds"], 600)
    return binding


async def recover_with_current_model(db, *, job_id, operation_id: uuid.UUID, identity):
    """按需刷新当前生效的初审/二审模型，不改写原始冻结输入。"""
    from app.clients.split_constants import SECONDARY_REVIEW_PURPOSE
    from app.services.imports.recognition import _freeze_binding, pipeline_version
    from app.services.imports.ai_review_config import REVIEW_PURPOSE, _validate_binding
    from app.models import ModelBinding
    from app.models.model_binding import ModelBindingStatus
    from app.services.settings.model_bindings import _chat_version_lock

    # 与该用途的激活、停用同用咨询锁；删除绑定不取咨询锁，故还需先锁当前行。
    # 配置锁均先于 job/paper/candidate，避免和既有配置事务发生锁序反转。
    for purpose in (REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE):
        await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(purpose))))
        await db.scalar(select(ModelBinding).where(
            ModelBinding.purpose == purpose, ModelBinding.status == ModelBindingStatus.active,
        ).with_for_update().execution_options(populate_existing=True))
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update()
                          .execution_options(populate_existing=True))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    await db.run_sync(lambda sync: restore_import_trace(sync, job))
    previous = deepcopy(_mapping(_mapping(job.stage_states).get(RECOVERY_STATE)))
    history = previous.get("_history") if isinstance(previous.get("_history"), list) else []
    if any(_mapping(item).get("operation_id") == str(operation_id) for item in [previous, *history]):
        await db.commit()
        return job, False
    if retired := retired_recognition_error(job.stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    if previous.get("status") in {"pending", "running"} or job.status in {ImportJobStatus.queued, ImportJobStatus.running}:
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "An AI review recovery is already active")
    paper = await db.scalar(select(Paper).where(Paper.id == job.paper_id).with_for_update()
                            .execution_options(populate_existing=True))
    latest_id, items = await db.run_sync(lambda sync: (_latest_job_id(sync, job), _manifest_items(sync, job)))
    if not _can_recover(job, paper, latest_id, items):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only current unfinished AI review failures may be recovered")
    candidates = await db.run_sync(lambda sync: _eligible_candidates(sync, job, lock=True, current_model=True))
    if not candidates:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "No untouched model-unavailable or call-failed AI reviews")
    verify_candidates = [
        row for row in candidates
        if _mapping(_mapping(row.split_evidence).get("ai_review")).get("status") == "needs_review"
    ]
    review_pipeline = pipeline_version(job.stage_inputs)
    binding = await _freeze_recovery_binding(db, review_pipeline)
    now = datetime.now(timezone.utc).isoformat()
    item = _current_manifest_item(job, items)
    marker = {
        "mode": "current_model_verify" if verify_candidates else "current_model_review_only",
        "operation_id": str(operation_id), "status": "pending",
        "candidate_ids": [str(row.id) for row in candidates],
        "request_parameters": {"max_attempts": 5, "retry_delay_seconds": 10},
        "binding": binding, "binding_fingerprint": canonical_hash(binding),
        "requested_at": now, "actor_user_id": str(identity.user_id),
        "paper_result_job_id": str(paper.current_result_job_id) if paper.current_result_job_id else None,
        "input_fingerprint": canonical_hash(job.stage_inputs),
        "manifest_item_id": str(item.id) if item else None,
    }
    if verify_candidates:
        secondary = await _freeze_binding(db, SECONDARY_REVIEW_PURPOSE, images=True, review_pipeline=review_pipeline)
        secondary["request_parameters"] = {**secondary["request_parameters"], "max_attempts": 2}
        _validate_binding(secondary, purpose=SECONDARY_REVIEW_PURPOSE)
        frozen_primary = _mapping(_mapping(_mapping(job.stage_inputs).get("ai_review")).get("binding")).get("binding_id")
        if secondary["binding_id"] in {binding["binding_id"], frozen_primary}:
            raise BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, "二次审核模型不能与初审模型相同")
        marker.update({
            "verify_candidate_ids": [str(row.id) for row in verify_candidates],
            "secondary_review": secondary,
            "secondary_review_fingerprint": canonical_hash(secondary),
        })
    else:
        marker["original_job"] = {
            "status": job.status.value, "current_stage": job.current_stage.value,
            "progress": str(job.progress) if job.progress is not None else None,
            "finished_at": job.finished_at.isoformat() if job.finished_at else None,
            "error_code": job.error_code, "error_detail": deepcopy(job.error_detail),
            "celery_task_id": job.celery_task_id,
        }
    if previous:
        previous.pop("_history", None)
        marker["_history"] = [*history, previous]
    states, outputs = deepcopy(job.stage_states or {}), deepcopy(job.stage_outputs or {})
    states["ai_review"] = {**_mapping(states.get("ai_review")), "status": "pending",
                           "attempt_token": None, "attempt_owner": None, "attempt_executor": None,
                           "attempt_expires_at": None, "finished_at": None}
    states[RECOVERY_STATE] = marker
    if verify_candidates:
        for stage in ("embedding", "deduplicating", "routing"):
            states[stage] = {"status": "pending", "recovery_operation_id": str(operation_id)}
            outputs.pop(stage, None)
        job.stage_outputs = outputs
        job.progress = min(job.progress or Decimal("0"), Decimal("0.5000"))
        job.error_code = None
        job.error_detail = None
    job.stage_states = states
    job.status, job.current_stage = ImportJobStatus.queued, ImportJobStage.embedding
    job.finished_at = None
    job.celery_task_id = None
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id,
                      action="import.ai_review_current_model_recovery_requested",
                      actor_user_id=identity.user_id, actor_role=identity.role.value,
                      import_job_id=job.id, paper_id=job.paper_id,
                      evidence={key: value for key, value in marker.items() if key != "_history"}))
    await db.commit()
    return job, True


async def retry_ai_review(db, *, job_id, operation_id: uuid.UUID, identity):
    """提交 pending 后返回 (job, should_dispatch)；任何已见 operation 都不刷新预算。"""
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update()
                          .execution_options(populate_existing=True))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, job))
    with trace_context(trace_id):
        previous = deepcopy(_mapping(_mapping(job.stage_states).get(RECOVERY_STATE)))
        history = previous.get("_history") if isinstance(previous.get("_history"), list) else []
        if any(_mapping(item).get("operation_id") == str(operation_id) for item in [previous, *history]):
            await db.commit()
            return job, False
        if retired := retired_recognition_error(job.stage_inputs):
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
        if (previous.get("status") in {"pending", "running"}
                or (previous.get("mode") == "current_model_review_only" and not previous.get("pipeline_finished_at"))
                or job.status in {ImportJobStatus.queued, ImportJobStatus.running}):
            raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "An AI review recovery is already active")
        paper = await db.scalar(select(Paper).where(Paper.id == job.paper_id).with_for_update()
                                .execution_options(populate_existing=True))
        latest_id, items = await db.run_sync(lambda sync: (_latest_job_id(sync, job), _manifest_items(sync, job)))
        if not _can_recover(job, paper, latest_id, items):
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only current unfinished technical AI review failures may be retried")
        candidates = await db.run_sync(lambda sync: _eligible_candidates(sync, job, lock=True))
        if not candidates:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "No untouched technical AI review failures are retryable")
        from app.services.imports.recognition import pipeline_version

        binding = await _freeze_recovery_binding(db, pipeline_version(job.stage_inputs))
        now = datetime.now(timezone.utc).isoformat()
        item = _current_manifest_item(job, items)
        marker = {
            "operation_id": str(operation_id), "status": "pending",
            "candidate_ids": [str(row.id) for row in candidates],
            "request_parameters": {"max_attempts": 5, "retry_delay_seconds": 10},
            "binding": binding, "binding_fingerprint": canonical_hash(binding),
            "requested_at": now, "actor_user_id": str(identity.user_id),
            "paper_result_job_id": str(paper.current_result_job_id) if paper.current_result_job_id else None,
            "input_fingerprint": canonical_hash(job.stage_inputs),
            "manifest_item_id": str(item.id) if item else None,
        }
        if previous:
            previous.pop("_history", None)
            marker["_history"] = [*history, previous]
        states, outputs = deepcopy(job.stage_states or {}), deepcopy(job.stage_outputs or {})
        # 只解除 run 级终态；逐题 questions/model_calls 和候选旧 record 留给执行器按 operation 接管。
        states["ai_review"] = {**_mapping(states.get("ai_review")), "status": "pending",
                               "attempt_token": None, "attempt_owner": None, "attempt_executor": None,
                               "attempt_expires_at": None, "finished_at": None}
        states[RECOVERY_STATE] = marker
        for stage in ("embedding", "deduplicating", "routing"):
            states[stage] = {"status": "pending", "recovery_operation_id": str(operation_id)}
            outputs.pop(stage, None)
        job.stage_states, job.stage_outputs = states, outputs
        old_status = job.status.value
        job.status = ImportJobStatus.queued
        job.current_stage = ImportJobStage.embedding
        job.progress = min(job.progress or Decimal("0"), Decimal("0.5000"))
        job.finished_at = None
        job.celery_task_id = None
        job.error_code = None
        job.error_detail = None
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, action="import.ai_review_retry_requested",
            actor_user_id=identity.user_id, actor_role=identity.role.value,
            import_job_id=job.id, paper_id=job.paper_id,
            changes={"status": {"old": old_status, "new": "queued"}},
            evidence={key: value for key, value in marker.items() if key != "_history"},
        ))
        await db.commit()
        return job, True


async def retry_candidate_ai_review(db, *, candidate_id: uuid.UUID, operation_id: uuid.UUID, identity):
    """仅对指定单道未人工触碰的 AI 审核技术故障候选题提交持久重审恢复，不重跑同卷其余题目。"""
    from app.clients.split_constants import SECONDARY_REVIEW_PURPOSE
    from app.models import ModelBinding
    from app.models.model_binding import ModelBindingStatus
    from app.services.imports.ai_review import _material_pointer, is_ai_review_retryable
    from app.services.imports.ai_review_config import REVIEW_PURPOSE, _validate_binding
    from app.services.imports.recognition import _freeze_binding, pipeline_version
    from app.services.questions.review import authorize_review_candidate, candidate_or_404
    from app.services.settings.model_bindings import _chat_version_lock

    initial = await candidate_or_404(db, candidate_id)
    await authorize_review_candidate(db, initial, identity)
    job_id = initial.import_job_id

    # 统一按 配置锁 -> job -> paper -> candidate 顺序加锁，兼容技术重审与当前模型恢复两条分支。
    for purpose in (REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE):
        await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(purpose))))
        await db.scalar(select(ModelBinding).where(
            ModelBinding.purpose == purpose, ModelBinding.status == ModelBindingStatus.active,
        ).with_for_update().execution_options(populate_existing=True))

    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update()
                          .execution_options(populate_existing=True))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, job))
    with trace_context(trace_id):
        previous = deepcopy(_mapping(_mapping(job.stage_states).get(RECOVERY_STATE)))
        history = previous.get("_history") if isinstance(previous.get("_history"), list) else []
        matched = next(
            (_mapping(item) for item in [previous, *history] if _mapping(item).get("operation_id") == str(operation_id)),
            None,
        )
        if matched is not None:
            if matched.get("candidate_ids") != [str(candidate_id)]:
                raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Operation ID already used for another recovery scope")
            await db.commit()
            return job, False
        if retired := retired_recognition_error(job.stage_inputs):
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
        if (previous.get("status") in {"pending", "running"}
                or (previous.get("mode") == "current_model_review_only" and not previous.get("pipeline_finished_at"))
                or job.status in {ImportJobStatus.queued, ImportJobStatus.running}):
            raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "An AI review recovery is already active")
        paper = await db.scalar(select(Paper).where(Paper.id == job.paper_id).with_for_update()
                                .execution_options(populate_existing=True))
        latest_id, items = await db.run_sync(lambda sync: (_latest_job_id(sync, job), _manifest_items(sync, job)))
        if not _can_recover(job, paper, latest_id, items):
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only current unfinished technical AI review failures may be retried")

        def _lock_target(sync):
            target = sync.scalar(
                select(QuestionCandidate)
                .where(QuestionCandidate.id == candidate_id, QuestionCandidate.import_job_id == job.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if target is None:
                return None, True
            linked = sync.scalar(
                select(PaperQuestion.candidate_id).where(PaperQuestion.candidate_id == target.id).limit(1)
            ) is not None
            return target, linked

        target, is_linked = await db.run_sync(_lock_target)
        if target is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
        if is_linked or _material_pointer(target, job) is None:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Candidate is no longer eligible for AI review retry")

        standard_retry = is_ai_review_retryable(target, job, current_model=False)
        current_retry = False if standard_retry else is_ai_review_retryable(target, job, current_model=True)
        if not standard_retry and not current_retry:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Candidate has no untouched technical AI review failure")

        review_pipeline = pipeline_version(job.stage_inputs)
        binding = await _freeze_recovery_binding(db, review_pipeline)
        now = datetime.now(timezone.utc).isoformat()
        item = _current_manifest_item(job, items)
        marker: dict[str, object] = {
            "operation_id": str(operation_id), "status": "pending",
            "candidate_ids": [str(target.id)],
            "request_parameters": {"max_attempts": 5, "retry_delay_seconds": 10},
            "binding": binding, "binding_fingerprint": canonical_hash(binding),
            "requested_at": now, "actor_user_id": str(identity.user_id),
            "paper_result_job_id": str(paper.current_result_job_id) if paper.current_result_job_id else None,
            "input_fingerprint": canonical_hash(job.stage_inputs),
            "manifest_item_id": str(item.id) if item else None,
        }
        reset_downstream = True
        audit_action = "import.ai_review_retry_requested"
        if not standard_retry:
            verify_only = _mapping(_mapping(target.split_evidence).get("ai_review")).get("status") == "needs_review"
            marker["mode"] = "current_model_verify" if verify_only else "current_model_review_only"
            audit_action = "import.ai_review_current_model_recovery_requested"
            if verify_only:
                secondary = await _freeze_binding(db, SECONDARY_REVIEW_PURPOSE, images=True, review_pipeline=review_pipeline)
                secondary["request_parameters"] = {**secondary["request_parameters"], "max_attempts": 2}
                _validate_binding(secondary, purpose=SECONDARY_REVIEW_PURPOSE)
                frozen_primary = _mapping(_mapping(_mapping(job.stage_inputs).get("ai_review")).get("binding")).get("binding_id")
                if secondary["binding_id"] in {binding["binding_id"], frozen_primary}:
                    raise BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, "二次审核模型不能与初审模型相同")
                marker.update({
                    "verify_candidate_ids": [str(target.id)],
                    "secondary_review": secondary,
                    "secondary_review_fingerprint": canonical_hash(secondary),
                })
            else:
                reset_downstream = False
                marker["original_job"] = {
                    "status": job.status.value, "current_stage": job.current_stage.value,
                    "progress": str(job.progress) if job.progress is not None else None,
                    "finished_at": job.finished_at.isoformat() if job.finished_at else None,
                    "error_code": job.error_code, "error_detail": deepcopy(job.error_detail),
                    "celery_task_id": job.celery_task_id,
                }
        if previous:
            previous.pop("_history", None)
            marker["_history"] = [*history, previous]
        states, outputs = deepcopy(job.stage_states or {}), deepcopy(job.stage_outputs or {})
        states["ai_review"] = {**_mapping(states.get("ai_review")), "status": "pending",
                               "attempt_token": None, "attempt_owner": None, "attempt_executor": None,
                               "attempt_expires_at": None, "finished_at": None}
        states[RECOVERY_STATE] = marker
        old_status = job.status.value
        if reset_downstream:
            for stage in ("embedding", "deduplicating", "routing"):
                states[stage] = {"status": "pending", "recovery_operation_id": str(operation_id)}
                outputs.pop(stage, None)
            job.stage_outputs = outputs
            job.progress = min(job.progress or Decimal("0"), Decimal("0.5000"))
            job.error_code = None
            job.error_detail = None
        job.stage_states = states
        job.status = ImportJobStatus.queued
        job.current_stage = ImportJobStage.embedding
        job.finished_at = None
        job.celery_task_id = None
        db.add(AuditEvent(
            entity_type="import_job", entity_id=job.id, action=audit_action,
            actor_user_id=identity.user_id, actor_role=identity.role.value,
            import_job_id=job.id, paper_id=job.paper_id,
            changes={"status": {"old": old_status, "new": "queued"}},
            evidence={**{key: value for key, value in marker.items() if key != "_history"}, "scope": "single_candidate"},
        ))
        await db.commit()
        return job, True
