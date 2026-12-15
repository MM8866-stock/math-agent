"""组卷网导入全库有界并发（默认 3 份，可在 1..4 内配置）。只在短事务内争用准入锁，跨阶段由任务状态占位。"""

from __future__ import annotations

from collections.abc import Collection
from datetime import datetime, timezone
import uuid

from sqlalchemy import and_, case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ZjwImportConcurrencyConfig,
)
from app.services.audit import build_changes
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.zjw import source_gate
from app.utils.tracing import normalize_trace_id

ZJW_IMPORT_MIN_CONCURRENCY = 1
ZJW_IMPORT_DEFAULT_CONCURRENCY = 3
ZJW_IMPORT_MAX_ALLOWED_CONCURRENCY = 4
ZJW_IMPORT_MAX_CONCURRENCY = ZJW_IMPORT_DEFAULT_CONCURRENCY
_ZJW_ADMISSION_LOCK = int.from_bytes(b"ZJW-ADM3", "big")
_CONCURRENCY_CONFIG_AUDIT_ID = uuid.uuid5(
    uuid.NAMESPACE_DNS, "zjw_import_concurrency_config:1"
)


def _zjw_job_predicate():
    return ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_ZJW_QUESTION


def _get_config(db: Session, *, for_update: bool = False) -> ZjwImportConcurrencyConfig:
    """读取全局唯一的并发行，缺失时幂等初始化为默认值。"""
    stmt = select(ZjwImportConcurrencyConfig).where(ZjwImportConcurrencyConfig.id == 1)
    if for_update:
        stmt = stmt.with_for_update()
    existing = db.scalar(stmt)
    if existing is not None:
        return existing
    db.execute(
        pg_insert(ZjwImportConcurrencyConfig)
        .values(id=1, max_concurrency=ZJW_IMPORT_DEFAULT_CONCURRENCY)
        .on_conflict_do_nothing(index_elements=[ZjwImportConcurrencyConfig.id])
    )
    config = db.scalar(stmt)
    assert config is not None
    return config


def get_zjw_import_max_concurrency(db: Session) -> int:
    """读取当前生效的组卷网导入全局并发上限；无配置行时使用默认值。"""
    value = db.scalar(
        select(ZjwImportConcurrencyConfig.max_concurrency).where(
            ZjwImportConcurrencyConfig.id == 1
        )
    )
    return ZJW_IMPORT_DEFAULT_CONCURRENCY if value is None else int(value)


def get_zjw_import_concurrency_status(db: Session) -> dict:
    """当前生效上限、允许范围与实时占用统计。"""
    config = db.scalar(
        select(ZjwImportConcurrencyConfig).where(ZjwImportConcurrencyConfig.id == 1)
    )
    predicate = _zjw_job_predicate()
    running = int(
        db.scalar(
            select(func.count(ImportJob.id)).where(
                ImportJob.status == ImportJobStatus.running, predicate
            )
        )
        or 0
    )
    queued = int(
        db.scalar(
            select(func.count(ImportJob.id)).where(
                ImportJob.status == ImportJobStatus.queued, predicate
            )
        )
        or 0
    )
    updated_at = config.updated_at if config is not None else None
    return {
        "max_concurrency": (
            ZJW_IMPORT_DEFAULT_CONCURRENCY if config is None else int(config.max_concurrency)
        ),
        "min_concurrency": ZJW_IMPORT_MIN_CONCURRENCY,
        "max_allowed_concurrency": ZJW_IMPORT_MAX_ALLOWED_CONCURRENCY,
        "default_concurrency": ZJW_IMPORT_DEFAULT_CONCURRENCY,
        "active_running_count": running,
        "active_queued_count": queued,
        "updated_at": updated_at.isoformat() if updated_at is not None else None,
    }


def update_zjw_import_max_concurrency(
    db: Session, *, max_concurrency: int, actor=None
) -> tuple[int, int]:
    """写入新的全局并发上限并记录审计，返回（更新前, 更新后）；调用方据此唤醒等待名额。"""
    value = int(max_concurrency)
    if not ZJW_IMPORT_MIN_CONCURRENCY <= value <= ZJW_IMPORT_MAX_ALLOWED_CONCURRENCY:
        raise ValueError(
            f"组卷网导入并发上限必须在 {ZJW_IMPORT_MIN_CONCURRENCY} 到 "
            f"{ZJW_IMPORT_MAX_ALLOWED_CONCURRENCY} 之间"
        )
    config = _get_config(db, for_update=True)
    previous = int(config.max_concurrency)
    if value != previous:
        config.max_concurrency = value
        config.updated_at = datetime.now(timezone.utc)
        db.add(
            AuditEvent(
                entity_type="zjw_import_concurrency",
                entity_id=_CONCURRENCY_CONFIG_AUDIT_ID,
                action="settings.zjw_import_concurrency_updated",
                actor_user_id=None if actor is None else actor.user_id,
                actor_role="system" if actor is None else actor.role.value,
                changes=build_changes(
                    {"max_concurrency": previous},
                    {"max_concurrency": value},
                ),
            )
        )
        db.flush()
    return previous, value


def has_free_zjw_import_slot(db: Session) -> bool:
    """全库组卷网整卷并发是否仍有可分配给等待批次的空槽（采集暂停时返回 False）。"""
    if source_gate.paused():
        return False
    max_concurrency = get_zjw_import_max_concurrency(db)
    occupied = int(
        db.scalar(
            select(func.count(ImportJob.id)).where(
                ImportJob.status.in_((ImportJobStatus.queued, ImportJobStatus.running)),
                _zjw_job_predicate(),
            )
        )
        or 0
    )
    return occupied < max_concurrency


def find_waiting_zjw_batches(
    db: Session,
    *,
    limit: int,
    exclude_batch_id: uuid.UUID | None = None,
    batch_ids: Collection[uuid.UUID] | None = None,
) -> list[tuple[uuid.UUID, str]]:
    """查找仍有待处理条目的运行中组卷网批次，按全库公平轮转优先级排序。

    排序优先级（从高到低）：
    1. running_count ASC：当前在跑份数越少越优先（多批并行自动摊平，单批独跑自然拿满）；
    2. has_queued_retry DESC：含排队重试条目（status=queued 且 job_id 非空）的批次优先；
    3. last_dispatched_at ASC：上次真正领取/执行任务的时刻越早越优先（不受对账刷新 batch.updated_at 污染）；
    4. ImportBatch.created_at ASC, ImportBatch.id ASC：稳定决胜。
    """
    if limit <= 0:
        return []
    if batch_ids is not None and not batch_ids:
        return []
    max_concurrency = get_zjw_import_max_concurrency(db)
    running_count = func.count(ImportBatchItem.id).filter(
        ImportBatchItem.status == ImportBatchItemStatus.running
    )
    pending_count = func.count(ImportBatchItem.id).filter(
        ImportBatchItem.status.in_(
            (ImportBatchItemStatus.queued, ImportBatchItemStatus.discovered)
        )
    )
    queued_retry_count = func.count(ImportBatchItem.id).filter(
        and_(
            ImportBatchItem.status == ImportBatchItemStatus.queued,
            ImportBatchItem.job_id.is_not(None),
        )
    )
    last_item_dispatched_at = func.max(ImportBatchItem.updated_at).filter(
        and_(
            ImportBatchItem.job_id.is_not(None),
            ImportBatchItem.status != ImportBatchItemStatus.queued,
        )
    )
    last_dispatched_at = func.coalesce(last_item_dispatched_at, ImportBatch.created_at)
    has_queued_retry_rank = case((queued_retry_count > 0, 0), else_=1)

    stmt = (
        select(ImportBatch.id, ImportBatch.trace_id)
        .join(ImportBatchItem, ImportBatchItem.batch_id == ImportBatch.id)
        .where(
            ImportBatch.source == "zjw",
            ImportBatch.execution_status == ImportBatchExecutionStatus.running,
        )
        .group_by(ImportBatch.id, ImportBatch.trace_id, ImportBatch.created_at)
        .having(
            pending_count > 0,
            running_count < max_concurrency,
        )
    )
    if batch_ids is not None:
        stmt = stmt.where(ImportBatch.id.in_(tuple(batch_ids)))
    if exclude_batch_id is not None:
        stmt = stmt.where(ImportBatch.id != exclude_batch_id)

    rows = db.execute(
        stmt.order_by(
            running_count.asc(),
            has_queued_retry_rank.asc(),
            last_dispatched_at.asc(),
            ImportBatch.created_at.asc(),
            ImportBatch.id.asc(),
        ).limit(limit)
    ).all()
    return [(row[0], normalize_trace_id(row[1]) or row[0].hex) for row in rows]


def find_dispatchable_queued_zjw_jobs(
    db: Session, *, limit: int
) -> list[tuple[uuid.UUID, str]]:
    """等待名额的组卷网直提任务；批次条目任务由批次推进唤醒。"""
    from app.services.imports.worker_leases import restore_import_trace

    if limit <= 0:
        return []
    batch_job_ids = select(ImportBatchItem.job_id).where(ImportBatchItem.job_id.is_not(None))
    jobs = list(
        db.scalars(
            select(ImportJob)
            .where(
                ImportJob.status == ImportJobStatus.queued,
                _zjw_job_predicate(),
                ImportJob.id.not_in(batch_job_ids),
            )
            .order_by(ImportJob.created_at, ImportJob.id)
            .limit(limit)
        )
    )
    return [(job.id, restore_import_trace(db, job)) for job in jobs]


def admit_zjw_import(
    db: Session,
    inputs: dict,
    *,
    job: ImportJob | None = None,
    limit: int | None = None,
) -> bool:
    """调用者已锁本批次或本任务，直到建单或 queued → running 提交才释放准入锁。

    解析版与普通版组卷网导入统一共享全库并发上限（默认 3，可在 1..4 内配置）：
    - 批次推进新建/续跑或直提任务在 Worker 抢不到名额时保持 queued，不创建任务或消耗重试；
    - 已进入 running 的任务推进下一阶段时，仅允许按创建时间与主键排序最靠前的 limit 个运行中任务继续；
    - 任一已占用名额的任务终态释放后，由批次完结递补或对账自动补位。
    """
    if inputs.get("pipeline_version") != PIPELINE_ZJW_QUESTION:
        return True
    # 未建单的批次和等待首个页面的直提任务不消耗名额或重试。已封存页面仍可本地处理。
    if source_gate.paused() and (job is None or (
        job.current_stage == ImportJobStage.extracting_questions
        and not ((job.stage_states or {}).get("extracting_questions") or {}).get("source_html_artifact_id")
    )):
        return False
    max_concurrency = max(
        ZJW_IMPORT_MIN_CONCURRENCY,
        int(limit) if limit is not None else get_zjw_import_max_concurrency(db),
    )
    zjw_predicate = _zjw_job_predicate()

    resuming = job is not None and job.status == ImportJobStatus.running
    if resuming:
        running_ids = set(
            db.scalars(
                select(ImportJob.id)
                .where(
                    ImportJob.status == ImportJobStatus.running,
                    zjw_predicate,
                )
                .order_by(ImportJob.created_at, ImportJob.id)
                .limit(max_concurrency)
            ).all()
        )
        return job.id in running_ids

    db.execute(select(func.pg_advisory_xact_lock(_ZJW_ADMISSION_LOCK)))

    # 单独发 SELECT，取得锁后以新的 READ COMMITTED 快照观察前一事务的提交。
    # 不锁任何其他任务行，避免与取消、清单重试及派发形成反向等待。
    statuses = (
        (ImportJobStatus.queued, ImportJobStatus.running)
        if job is None
        else (ImportJobStatus.running,)
    )
    occupied = int(
        db.scalar(
            select(func.count(ImportJob.id)).where(
                ImportJob.status.in_(statuses),
                zjw_predicate,
            )
        )
        or 0
    )
    if occupied >= max_concurrency:
        return False
    if job is not None:
        job.status = ImportJobStatus.running
    return True
