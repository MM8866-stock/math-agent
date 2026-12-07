"""按 ImportJob 的冻结流水线逐阶段推进。

一次调用只跑一个可执行阶段，是否继续由返回值交给 Celery 入口。
人工区域审核会暂停；阶段与冻结版本不符则失败，不会改跑另一条流水线。
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import logging
import uuid

from sqlalchemy import delete

from app.models import AuditEvent, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, PaperQuestion, Question, QuestionCandidate
from app.services.imports.recognition import (
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    PIPELINE_ZJW_QUESTION,
    locating_pending_error,
    pipeline_version,
)
from app.services.imports.ai_review_recovery import assert_recovery_current_sync
from app.services.imports.stages.embed import (
    cancel_embedding_if_requested,
    embedding_claim_failure_context,
    lock_embedding_failure_job,
    run_embedding,
)
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    ImportStageFailurePending,
    ImportStageFailurePersisted,
    ImportStageSuperseded,
    prepare_standard_pdf,
)
from app.services.imports.stages.route import run_route
from app.services.imports.stages.split import run_split
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import trace_context
from app.utils.errors import BusinessError

logger = logging.getLogger(__name__)

# legacy：标准 PDF → MinerU → 整卷切题 → 向量 → 去重占位 → 分流。
# region-v1：历史流水线；其定位已退役（排队前与派发前拒绝），只保留定位完成后的下游续跑。
# mineru-region-v1：先有 MinerU 产物，再走同一套区域确认；只执行当前 v4 定位。
# deduplicating 只改阶段状态，没有外部执行器。
STAGE_ORDER = ("preparing_pdf", "mineru", "splitting", "embedding", "deduplicating", "routing")
_REGION_ORDER = (
    "preparing_pdf",
    "locating_questions",
    "awaiting_region_review",
    "extracting_questions",
    "embedding",
    "deduplicating",
    "routing",
)
_MINERU_REGION_ORDER = (
    "preparing_pdf",
    "mineru",
    "locating_questions",
    "awaiting_region_review",
    "extracting_questions",
    "embedding",
    "deduplicating",
    "routing",
)
_ZJW_QUESTION_ORDER = ("extracting_questions", "embedding", "deduplicating", "routing")
_RUNNERS = {
    "preparing_pdf": prepare_standard_pdf,
    "mineru": run_mineru,
    "splitting": run_split,
    "embedding": run_embedding,
    "routing": run_route,
    "locating_questions": run_locating_questions,
    "extracting_questions": run_extracting_questions,
}
_QUESTION_REVIEW_SUMMARY = "识别完成，待题目审核"


def next_stage(stage: str | None, *, status: str | None = None, pipeline: str | None = None) -> str | None:
    """终态、未知版本或已是末阶段时返回 None，否则返回冻结顺序里的下一阶段。"""
    if status in {"succeeded", "cancelled", "failed", "skipped_duplicate"}:
        return None
    if pipeline is None:
        version = PIPELINE_LEGACY
    else:
        try:
            version = pipeline_version({"pipeline_version": pipeline})
        except BusinessError:
            return None
    if version == PIPELINE_MINERU_REGION:
        order = _MINERU_REGION_ORDER
    elif version == PIPELINE_REGION:
        order = _REGION_ORDER
    elif version == PIPELINE_ZJW_QUESTION:
        order = _ZJW_QUESTION_ORDER
    else:
        order = STAGE_ORDER
    if stage is None:
        return order[0]
    try:
        return order[order.index(stage) + 1]
    except (ValueError, IndexError):
        return None


def dispatch_decision(stage: str | None, stage_inputs, status: str | None) -> str:
    """返回 run、pause 或 fail。错阶段失败，不会改跑 splitting。"""

    if status == "awaiting_region_review" or stage == "awaiting_region_review":
        return "pause"
    try:
        version = pipeline_version(stage_inputs)
    except BusinessError:
        return "fail"
    current = stage or "preparing_pdf"
    if version == PIPELINE_MINERU_REGION:
        allowed = _MINERU_REGION_ORDER
    elif version == PIPELINE_REGION:
        allowed = _REGION_ORDER
    elif version == PIPELINE_ZJW_QUESTION:
        allowed = _ZJW_QUESTION_ORDER
    else:
        allowed = STAGE_ORDER
    if current not in allowed or (current not in _RUNNERS and current != "deduplicating"):
        return "fail"
    return "run"


def run_import_job(db, job_id: uuid.UUID) -> bool:
    """最多推进一个阶段。True 表示调用方应再排一次；False 表示暂停、失败、收尾或本次已过期。"""
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        db.commit()
        return False
    trace_id = restore_import_trace(db, job)
    stage = job.current_stage.value if job.current_stage else "preparing_pdf"
    with trace_context(trace_id, stage=stage):
        logger.info("import job %s stage %s started", job_id, stage,
                    extra={"job_id": str(job_id), "stage": stage})
        try:
            queue_next = _run_import_job_locked(db, job_id, job)
        except Exception as exc:
            logger.error("import job %s stage %s failed (%s)", job_id, stage, type(exc).__name__,
                         extra={"job_id": str(job_id), "stage": stage})
            raise
        logger.info("import job %s stage %s finished; continue=%s", job_id, stage, queue_next,
                    extra={"job_id": str(job_id), "stage": stage})
        return queue_next


def _run_import_job_locked(db, job_id: uuid.UUID, job: ImportJob) -> bool:
    if job.status in {ImportJobStatus.succeeded, ImportJobStatus.cancelled, ImportJobStatus.skipped_duplicate}:
        db.commit()
        return False
    if job.cancel_requested:
        _cancel(db, job)
        db.commit()
        return False
    stage = job.current_stage.value if job.current_stage else "preparing_pdf"
    decision = dispatch_decision(stage, job.stage_inputs, job.status.value if job.status else None)
    if decision == "pause":
        db.commit()
        return False
    if decision == "fail":
        logger.warning("import job %s stage %s failed: unsupported pipeline stage", job_id, stage,
                       extra={"job_id": str(job_id), "stage": stage})
        _fail_route(db, job)
        db.commit()
        return False
    # 旧队列或对账重投：后续仍需定位而冻结的是已退役定位协议时，在任何阶段（含整卷 OCR）
    # 执行前失败关闭，不静默返回、不发外部请求；定位已完成的下游续跑照常推进。
    retired = locating_pending_error(job.stage_inputs, stage)
    if retired and job.status in {ImportJobStatus.queued, ImportJobStatus.running}:
        logger.warning("import job %s stage %s failed: retired locating protocol", job_id, stage,
                       extra={"job_id": str(job_id), "stage": stage})
        _fail_retired_locating(db, job, stage, retired)
        db.commit()
        return False
    previous_stage = stage
    previous_status = job.status
    try:
        version = pipeline_version(job.stage_inputs)
    except BusinessError:
        version = None
    if stage == "deduplicating":
        try:
            assert_recovery_current_sync(db, job)
        except ImportStageSuperseded:
            db.rollback()
            return False
        _complete_deduplicating(db, job)
        db.commit()
        return True
    # 无已领 attempt 的异常也只能写本次派发的精确基线，不能仅认同 stage/running。
    dispatch_context = embedding_claim_failure_context(job) if stage == "embedding" else None
    # 先提交并放开行锁。阶段自己领取租约并调用外部服务，不能占着 ImportJob。
    db.commit()
    try:
        _run_stage(db, job_id, stage)
    except ImportStageFailurePending as failure:
        # 未完成的失败事务不是 persisted，也不能以普通 Exception 重领 B 写失败。
        # 验归属与可见失败在同一个最终持锁事务完成；保留原异常的安全类型文案。
        logger.error("import job %s stage %s failure persistence raised (%s)",
                     job_id, stage, type(failure.cause).__name__,
                     extra={"job_id": str(job_id), "stage": stage})
        db.rollback()
        if failure.context.job_id != job_id or failure.context.stage != stage:
            raise
        try:
            job = lock_embedding_failure_job(db, failure.context)
        except ImportStageSuperseded:
            db.rollback()
            return False
        if not cancel_embedding_if_requested(db, job):
            _fail_unexpected(db, job, stage, failure.cause)
        db.commit()
        return False
    except ImportStageFailurePersisted:
        # 阶段已经在自己的所有权事务中提交失败/取消。这里不重新认领任务：
        # 提交与上抛之间用户可能已重试，同一阶段的 running 已属于新尝试。
        db.rollback()
        return False
    except ImportStageSuperseded:
        # 本次派发读到的阶段已被另一个执行推进或定稿。放弃这次执行即可：
        # 阶段自身没有改动任务，重新排队只会再抢一次同样过期的阶段。
        # 例外：取消请求也会让阶段以 superseded 退出（识别侧 _prepare_question /
        # _publish_candidates 只探测 cancel_requested 就抛出）。此时必须按既有取消
        # 语义收尾，否则 job/item 会一直停在 running，直到阶段租约（2 小时）过期。
        db.rollback()
        job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
        if job is not None and _cancel_if_requested(db, job):
            db.commit()
        else:
            db.rollback()
        return False
    except Exception as exc:
        # 阶段抛出未归类异常：必须落成可见失败。否则任务停在 running，阶段租约到期后由
        # 对账重投，同一个异常无限重复，界面既不报错也不推进。置 failed 后可按既有的
        # 「重试失败阶段」入口从本阶段续跑。
        logger.error("import job %s stage %s raised an unexpected error (%s)", job_id, stage, type(exc).__name__,
                     extra={"job_id": str(job_id), "stage": stage})
        db.rollback()
        if dispatch_context is not None:
            # 尚未建立 attempt 的真实错误：最终事务仍须核最初派发的不可变基线。
            try:
                job = lock_embedding_failure_job(db, dispatch_context)
            except ImportStageSuperseded:
                db.rollback()
                return False
        else:
            job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
        if job is not None and not _cancel_if_requested(db, job):
            # A late worker must not overwrite a replacement/manual recovery result.
            if job.current_stage is not None and job.current_stage.value == stage:
                if job.status is ImportJobStatus.running:
                    _fail_unexpected(db, job, stage, exc)
                elif job.status is ImportJobStatus.failed and isinstance(exc, ImportStageError):
                    # MinerU commits its classified failure before raising. Only the
                    # exact snapshot committed by this invocation may be recovered.
                    failure = getattr(exc, "crop_recovery_failure", None)
                    current = (job.stage_states or {}).get(stage) or {}
                    if (stage == "mineru" and failure and current == failure and current.get("status") == "failed"
                            and (current.get("error") or {}).get("code") == exc.code == job.error_code):
                        from app.services.imports.crop_recovery import try_automatic
                        try_automatic(db, job, stage)
        db.commit()
        return False
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None or job.status in {ImportJobStatus.failed, ImportJobStatus.cancelled}:
        if job is not None and job.status == ImportJobStatus.failed:
            from app.services.imports.crop_recovery import try_automatic
            try_automatic(db, job, stage)
            logger.warning("import job %s stage %s failed", job_id, stage,
                           extra={"job_id": str(job_id), "stage": stage})
        db.commit()
        return False
    if _cancel_if_requested(db, job):
        # 阶段执行期间收到的取消请求：不得继续定稿，也不得排下一段。
        db.commit()
        return False
    routing_status = ((job.stage_states or {}).get("routing") or {}).get("status")
    # 分流成功即收尾：新版只登记题目审核，旧版才切换试卷的当前结果。
    if job.current_stage == ImportJobStage.routing and routing_status == "succeeded":
        _finalize(db, job)
        db.commit()
        return False
    # 新版若停在人工审核而不是 succeeded，同样不替换正式试卷关联。
    if (
        version in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}
        and job.current_stage == ImportJobStage.routing
        and routing_status == "awaiting_human_review"
    ):
        _finalize(db, job)
        db.commit()
        return False
    # 阶段和状态都没变，说明这次没有推进。不再排队，避免空转。
    if (
        version in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}
        and job.current_stage is not None
        and job.current_stage.value == previous_stage
        and job.status == previous_status
    ):
        db.commit()
        return False
    db.commit()
    return True


def _complete_deduplicating(db, job):
    """去重没有外部调用：记成功并把当前阶段拨到 routing，分流留到下一次派发。"""
    states = dict(job.stage_states or {})
    states["deduplicating"] = {"status": "succeeded", "progress": 1.0, "finished_at": datetime.now(timezone.utc).isoformat(), "error": None}
    job.stage_states = states
    job.current_stage = ImportJobStage.routing
    job.progress = max(job.progress, Decimal("0.7200"))
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.deduplicating_succeeded", actor_role="system", import_job_id=job.id, paper_id=job.paper_id))


def _finalize(db, job):
    """旧流水线在此切换试卷当前结果。新版只登记待题目审核，终审前不改正式关联。"""
    try:
        version = pipeline_version(job.stage_inputs)
    except BusinessError:
        _fail_route(db, job)
        return
    if "recognition_review" in (job.stage_inputs or {}) or version in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}:
        _record_question_review(db, job)
        return
    paper = db.get(Paper, job.paper_id, with_for_update=True)
    if paper is None:
        raise RuntimeError("import paper is unavailable")
    pending = _pending_relations(db, job)
    db.execute(delete(PaperQuestion).where(PaperQuestion.paper_id == paper.id, PaperQuestion.linked_by_job_id.is_distinct_from(job.id)))
    for candidate, question in pending:
        db.add(
            PaperQuestion(
                paper_id=paper.id,
                question_id=question.id,
                candidate_id=candidate.id,
                source_order=candidate.source_order,
                question_no=candidate.question_no,
                page_range=candidate.page_range,
                markdown_span=candidate.markdown_span,
                block_ids=candidate.block_ids,
                source_evidence={"route": "reprocess"},
                linked_by_job_id=job.id,
            )
        )
    paper.current_result_job_id = job.id
    job.status = ImportJobStatus.succeeded
    job.finished_at = datetime.now(timezone.utc)
    job.progress = 1
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.result_switched", actor_role="system", import_job_id=job.id, paper_id=paper.id))
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    prune_superseded_failed_jobs_sync(db, paper_id=paper.id, keep_job_id=job.id)


def _review_status(payload: object) -> str | None:
    if not isinstance(payload, dict):
        return None
    status = payload.get("status")
    return status if isinstance(status, str) and status else None


def _record_question_review(db, job) -> None:
    """自动处理可以结束，但第二次人工审核前不替换正式试卷关系。

    进度定为 1。已经离开 pending 的审核状态在重复收尾时保持原样。
    """

    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    outputs = dict(job.stage_outputs or {})
    state_status = _review_status(states.get("question_review"))
    output_status = _review_status(outputs.get("question_review"))
    decided = any(status not in {None, "pending"} for status in (state_status, output_status))
    if not decided:
        review = dict(outputs.get("question_review") or {})
        summary = review.get("summary") or _QUESTION_REVIEW_SUMMARY
        states["question_review"] = {
            **review,
            "status": "pending",
            "summary": summary,
            "finished_at": now.isoformat(),
        }
        outputs["question_review"] = {**review, "status": "pending", "summary": summary}
        job.stage_states = states
        job.stage_outputs = outputs
        db.add(
            AuditEvent(
                entity_type="import_job",
                entity_id=job.id,
                action="import.question_review_pending",
                actor_role="system",
                evidence={"summary": summary},
                import_job_id=job.id,
                paper_id=job.paper_id,
            )
        )
    job.status = ImportJobStatus.succeeded
    job.finished_at = now
    job.progress = 1
    job.error_code = None
    job.error_detail = None
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    prune_superseded_failed_jobs_sync(db, paper_id=job.paper_id, keep_job_id=job.id)


def _fail_route(db, job) -> None:
    """当前阶段不属于这条冻结流水线。失败且不可重试，禁止退回旧切题。"""
    now = datetime.now(timezone.utc)
    stage = job.current_stage.value if job.current_stage else "dispatch"
    message = "导入阶段与冻结流水线不匹配，未回退到历史切题"
    states = dict(job.stage_states or {})
    state = dict(states.get(stage) or {})
    state.update(
        {
            "status": "failed",
            "finished_at": now.isoformat(),
            "error": {"code": "PIPELINE_STAGE_UNSUPPORTED", "message": message, "retryable": False},
        }
    )
    states[stage] = state
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.finished_at = now
    job.error_code = "PIPELINE_STAGE_UNSUPPORTED"
    job.error_detail = {"message": message, "retryable": False}
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.pipeline_route_rejected",
            actor_role="system",
            reason=message,
            import_job_id=job.id,
            paper_id=job.paper_id,
        )
    )


def _fail_retired_locating(db, job, stage: str, message: str) -> None:
    """冻结的定位协议已退役而后续仍需定位：在派发前失败关闭，不运行任何阶段、不发外部请求。"""
    now = datetime.now(timezone.utc)
    states = dict(job.stage_states or {})
    state = dict(states.get(stage) or {})
    state.update(
        {
            "status": "failed",
            "finished_at": now.isoformat(),
            "error": {"code": "REGION_LAYOUT_VERSION", "message": message, "retryable": False},
        }
    )
    states[stage] = state
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.finished_at = now
    job.error_code = "REGION_LAYOUT_VERSION"
    job.error_detail = {"message": message, "retryable": False}
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.pipeline_route_rejected",
            actor_role="system",
            reason=message,
            import_job_id=job.id,
            paper_id=job.paper_id,
        )
    )


_UNEXPECTED_STAGE_CODE = "IMPORT_STAGE_UNEXPECTED"


def _fail_unexpected(db, job, stage: str, exc: Exception) -> None:
    """阶段抛出未归类异常：落成可见失败，不让任务停在 running 被无限重投。

    阶段可能已把 current_stage 拨到下一段才抛错；失败属于本段，因此把任务停回本段，
    界面按 current_stage 读阶段错误，重试也从本段续跑。
    """

    now = datetime.now(timezone.utc)
    message = _unexpected_stage_message(exc)
    states = dict(job.stage_states or {})
    state = dict(states.get(stage) or {})
    state.update(
        {
            "status": "failed",
            "finished_at": now.isoformat(),
            "error": {"code": _UNEXPECTED_STAGE_CODE, "message": message, "retryable": False},
        }
    )
    states[stage] = state
    job.stage_states = states
    job.current_stage = ImportJobStage(stage)
    job.status = ImportJobStatus.failed
    job.finished_at = now
    job.error_code = _UNEXPECTED_STAGE_CODE
    job.error_detail = {"message": message, "retryable": False}
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=job.id,
            action="import.stage_unexpected_error",
            actor_role="system",
            reason=message,
            import_job_id=job.id,
            paper_id=job.paper_id,
        )
    )


def _unexpected_stage_message(exc: Exception) -> str:
    """未归类异常的可见原因：业务错误用它自己的用户文案，其余只报类型名。

    未归类异常可能夹带内部地址或凭证，除 BusinessError 的用户文案外不落原文。
    """

    message = exc.message if isinstance(exc, BusinessError) else None
    if isinstance(message, str) and message.strip():
        return message.strip()[:200]
    return f"{type(exc).__name__}: 导入阶段执行中断，未产出可交付结果"


def _pending_relations(db, job):
    """首次导入的关联已在分流时写入。只有重跑才按本次 routing 关系整卷替换。"""
    if job.job_type is ImportJobType.initial_import:
        return []
    routing = (job.stage_outputs or {}).get("routing")
    raw_relations = routing.get("relations") if isinstance(routing, dict) else None
    if not isinstance(raw_relations, list):
        raise RuntimeError("reprocess routing relations are unavailable")
    pending = []
    for item in raw_relations:
        try:
            candidate_id = uuid.UUID(item["candidate_id"])
            question_id = uuid.UUID(item["question_id"])
        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError("reprocess routing relation is invalid") from exc
        candidate = db.get(QuestionCandidate, candidate_id, with_for_update=True)
        question = db.get(Question, question_id, with_for_update=True)
        if (
            candidate is None
            or candidate.import_job_id != job.id
            or question is None
        ):
            raise RuntimeError("reprocess routing relation is invalid")
        pending.append((candidate, question))
    return pending


def _cancel(db, job):
    """只把本任务标为已取消并记审计，不回滚已经发布的题目或试卷关联。"""
    job.status = ImportJobStatus.cancelled
    job.finished_at = datetime.now(timezone.utc)
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.cancelled", actor_role="system", import_job_id=job.id, paper_id=job.paper_id))


def _cancel_if_requested(db, job) -> bool:
    """确实收到取消请求且任务仍活动时，沿既有取消语义收尾。

    普通 superseded（token 被替代）或已终态的任务不得被改写；返回 True 表示
    调用方必须立即停止推进。
    """
    if not job.cancel_requested or job.status not in (
        ImportJobStatus.queued,
        ImportJobStatus.running,
    ):
        return False
    _cancel(db, job)
    return True


def _run_stage(db, job_id: uuid.UUID, stage: str) -> None:
    """实验任务在逐题识别阶段走双路评估：只复用底层识别，不生成候选题。"""

    if stage == "extracting_questions":
        from app.services.imports.recognition import evaluation_enabled
        from app.services.imports.recognition_eval import run_recognition_evaluation

        job = db.get(ImportJob, job_id)
        if job is not None and evaluation_enabled(job.stage_inputs):
            run_recognition_evaluation(db, job_id)
            return
    _RUNNERS[stage](db, job_id)
