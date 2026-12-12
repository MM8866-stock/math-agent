"""组卷网发现批次的状态投影与可见性。

HTTP 与 RPC 共用同一份投影：批次的字段一旦分叉，两端就会给出不同的状态，
前端轮询到的进度和 RPC 客户端看到的进度会对不上。可见性规则也在这里唯一实现。
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import Uuid, case, func, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity, UserRole
from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobType,
    Paper,
    PaperQuestion,
)
from app.services.audit import append_audit_event
from app.services.imports.manifest_reservations import release_unexecuted_cancelled_discovery_items
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.status_contracts import ACTIVE_IMPORT_JOB_STATUSES
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import trace_context

# 发现仍在推进的状态；不在这三个里的批次已经终态，取消没有意义。
ACTIVE_DISCOVERY_STATUSES = frozenset({"pending", "running", "paused"})

# 明细一次最多投影 200 项；再多只置 items_truncated，不无限放大响应。
MANIFEST_ITEM_LIMIT = 200
# 没有批次项行时（旧批次或发现尚未落项）用任务状态回退成计数，键与项状态同名。
_JOB_STATUS_FALLBACK = {
    "succeeded": "awaiting_review",
    "skipped_duplicate": "skipped",
    "awaiting_region_review": "running",
}


def batch_view(batch: ImportBatch, *, dispatch_pending: bool = False) -> dict[str, object]:
    """把批次行投影成接口层字段；`reason` 取自 error_summary。

    返回**完整** ZjwBatchView 形状：清单字段（items/counts/items_truncated/current_item）
    在没有查库时给空默认值，`batch_manifest` 再补齐真实内容。
    """

    reason = batch.error_summary.get("reason") if batch.error_summary else None
    return {
        "batch_id": batch.id,
        "trace_id": batch.trace_id,
        # 两阶段串行导入新增的执行态字段：HTTP 与 RPC 都要投影，否则切换后前端拿不到。
        "execution_status": batch.execution_status.value,
        "started_at": batch.started_at,
        "paused_at": batch.paused_at,
        "completed_at": batch.completed_at,
        "execution_error": batch.execution_error,
        "status": batch.discovery_status.value,
        "scanned_pages": batch.pages_scanned,
        "discovered": batch.discovered_count,
        "new": batch.created_count,
        "skipped": batch.duplicate_skipped_count,
        "restricted": batch.restricted_count,
        "reason": reason,
        "cancel_requested": batch.cancel_requested,
        "polling_url": f"/api/v1/imports/batches/{batch.id}",
        "dispatch_pending": dispatch_pending,
        # 清单字段的空默认值；batch_manifest 会覆盖成真实内容。
        "items": [],
        "counts": {},
        "items_truncated": False,
        "current_item": None,
    }


async def visible_batch(db: AsyncSession, batch_id: uuid.UUID, *, identity: Identity) -> ImportBatch:
    """取创建者或管理员可见的批次；不可见与不存在同样按 404，不泄露批次是否存在。"""

    batch = await db.scalar(select(ImportBatch).where(ImportBatch.id == batch_id))
    if batch is None or (
        identity.role is not UserRole.admin and batch.created_by != identity.user_id
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    return batch


async def request_discovery_cancel(
    db: AsyncSession, batch_id: uuid.UUID, *, identity: Identity
) -> ImportBatch:
    """请求取消批次发现并返回取消后的批次。

    HTTP 与 RPC 共用这一份实现：取消是写操作，两端的权限判定、终态判定与乐观并发处理
    必须完全一致，否则同一个批次会因入口不同而得到不同结果。

    `paused` 或尚未被领取的 `pending` 直接转终态 `cancelled`；若并发已被
    worker 领取成 `running`，只置 `cancel_requested`，由 worker 或过期租约收尾。
    """

    row = (
        await db.execute(
            select(ImportBatch.created_by, ImportBatch.discovery_status).where(
                ImportBatch.id == batch_id
            )
        )
    ).one_or_none()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    if identity.role is not UserRole.admin and row.created_by != identity.user_id:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the batch creator or an administrator may cancel discovery",
        )
    active_statuses = {
        ImportBatchDiscoveryStatus.pending,
        ImportBatchDiscoveryStatus.running,
        ImportBatchDiscoveryStatus.paused,
    }
    if row.discovery_status not in active_statuses:
        raise BusinessError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            f"Discovery is already terminal: {row.discovery_status.value}",
        )
    # Serialize against claim/reconciliation before choosing terminal vs request-only
    # cancellation; an initial running snapshot may have become pending meanwhile.
    authority = await db.scalar(
        select(ImportBatch).where(ImportBatch.id == batch_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if authority is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    previous_status = authority.discovery_status
    if previous_status not in active_statuses:
        raise BusinessError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            f"Discovery is already terminal: {previous_status.value}",
        )
    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, authority))
    with trace_context(trace_id):
        now = datetime.now(timezone.utc)
        batch = None
        if previous_status in {
            ImportBatchDiscoveryStatus.paused,
            ImportBatchDiscoveryStatus.pending,
        }:
            batch = await db.scalar(
                update(ImportBatch)
                .where(
                    ImportBatch.id == batch_id,
                    ImportBatch.discovery_status == previous_status,
                )
                .values(
                    cancel_requested=True,
                    discovery_status=ImportBatchDiscoveryStatus.cancelled,
                    discovery_run_token=None,
                    discovery_lease_expires_at=None,
                    error_summary={
                        "reason": "cancel_requested",
                        "cancelled_at": now.isoformat(),
                    },
                    updated_at=now,
                    version=ImportBatch.version + 1,
                )
                .returning(ImportBatch)
            )
            if batch is not None:
                await db.run_sync(
                    lambda sync: release_unexecuted_cancelled_discovery_items(sync, batch_id)
                )
                await append_audit_event(
                    db,
                    entity_type="import_batch",
                    entity_id=batch_id,
                    action="import.zjw_discovery_cancelled",
                    actor=identity,
                    reason="cancel_requested",
                    evidence={"previous_status": previous_status.value, "completed_at": now},
                )
        if batch is None:
            batch = await db.scalar(
                update(ImportBatch)
                .where(
                    ImportBatch.id == batch_id,
                    ImportBatch.discovery_status == ImportBatchDiscoveryStatus.running,
                )
                .values(
                    cancel_requested=True,
                    updated_at=now,
                    version=ImportBatch.version + 1,
                )
                .returning(ImportBatch)
            )
        if batch is None:
            current_status = await db.scalar(
                select(ImportBatch.discovery_status).where(ImportBatch.id == batch_id)
            )
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                f"Discovery is already terminal: {current_status.value}",
            )
        await db.commit()
        return batch


def _question_review_succeeded_expr():
    """关联导入任务的题目审核已定稿（question_review.status == 'succeeded'）的 SQL 条件。"""

    return func.coalesce(
        ImportJob.stage_states["question_review"]["status"].astext == "succeeded",
        False,
    )


def _projected_item_status(
    status: ImportBatchItemStatus, *, review_finalized: bool = False
) -> str:
    """把已通过 AI/人工定稿的 awaiting_review 项对外投影为 completed，兼容旧数据。"""

    if status is ImportBatchItemStatus.awaiting_review and review_finalized:
        return "completed"
    return status.value


def item_view(item: ImportBatchItem, *, review_finalized: bool = False) -> dict[str, object]:
    """把批次项行投影成接口层字段；HTTP 的 ZjwBatchItemDto 与 RPC 共用这一份。

    除 `updated_at` 外都可为空：尚未识别出题面/试卷/任务时字段就是 null，
    不用零值冒充「已识别」。
    """

    return {
        "id": item.id,
        "source_order": item.source_order,
        "source_url": item.source_url,
        "paper_title": item.paper_title,
        "paper_id": item.paper_id,
        "job_id": item.job_id,
        "status": _projected_item_status(item.status, review_finalized=review_finalized),
        "error_code": item.error_code,
        "error_detail": item.error_detail,
        "updated_at": item.updated_at,
    }


async def batch_counts(db: AsyncSession, batch: ImportBatch) -> dict[str, int]:
    """批次项按状态计数；没有项行时回退用任务状态，键与项状态同名。

    HTTP 的 `_batch_manifest` 与 RPC 列表/详情共用这一份，避免两端计数分叉。
    """

    finalized = _question_review_succeeded_expr().label("review_finalized")
    rows = await db.execute(
        select(ImportBatchItem.status, finalized, func.count())
        .outerjoin(ImportJob, ImportJob.id == ImportBatchItem.job_id)
        .where(ImportBatchItem.batch_id == batch.id)
        .group_by(ImportBatchItem.status, finalized)
    )
    counts: dict[str, int] = {}
    for status, is_finalized, count in rows:
        key = _projected_item_status(status, review_finalized=bool(is_finalized))
        counts[key] = counts.get(key, 0) + count
    if counts:
        return counts
    jobs = await db.execute(
        select(ImportJob.status, finalized, func.count())
        .where(ImportJob.batch_id == batch.id)
        .group_by(ImportJob.status, finalized)
    )
    for status, is_finalized, count in jobs:
        if status.value == "succeeded" and bool(is_finalized):
            key = "completed"
        else:
            key = _JOB_STATUS_FALLBACK.get(status.value, status.value)
        counts[key] = counts.get(key, 0) + count
    return counts


async def batch_manifest(db: AsyncSession, batch: ImportBatch) -> dict[str, object]:
    """批次清单投影：批次字段 + counts + items + items_truncated + current_item。

    唯一实现；HTTP 的 `_batch_manifest` 与 RPC 的 GetImportBatch 都从这里取，
    否则切换入口后前端轮询拿到的字段会分叉。
    """

    manifest = batch_view(batch)
    manifest["counts"] = await batch_counts(db, batch)
    finalized = _question_review_succeeded_expr().label("review_finalized")
    rows = (
        await db.execute(
            select(ImportBatchItem, finalized)
            .outerjoin(ImportJob, ImportJob.id == ImportBatchItem.job_id)
            .where(ImportBatchItem.batch_id == batch.id)
            .order_by(ImportBatchItem.source_order)
            .limit(MANIFEST_ITEM_LIMIT + 1)
        )
    ).all()
    manifest["items"] = [
        item_view(item, review_finalized=bool(is_finalized))
        for item, is_finalized in rows[:MANIFEST_ITEM_LIMIT]
    ]
    manifest["items_truncated"] = len(rows) > MANIFEST_ITEM_LIMIT
    current = await db.scalar(
        select(ImportBatchItem).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.status == ImportBatchItemStatus.running,
        )
    )
    if current is None and (batch.execution_error or {}).get("item_id"):
        try:
            failed_id = uuid.UUID(str(batch.execution_error["item_id"]))
        except (ValueError, TypeError):
            failed_id = None
        if failed_id is not None:
            current = await db.scalar(
                select(ImportBatchItem).where(
                    ImportBatchItem.id == failed_id,
                    ImportBatchItem.batch_id == batch.id,
                    ImportBatchItem.status == ImportBatchItemStatus.failed,
                )
            )
    manifest["current_item"] = item_view(current) if current else None
    return manifest


async def list_batches(
    db: AsyncSession, *, identity: Identity, page: int = 1, page_size: int = 20
) -> dict[str, object]:
    """按 created_at/id 降序分页列出可见的组卷网批次，附摘要与计数。

    非管理员只看自己创建的批次；总数与页数据用同一套过滤条件，
    否则分页末页会出现「有总数却取不到行」。
    """

    filters = [ImportBatch.source == "zjw"]
    if identity.role is not UserRole.admin:
        filters.append(ImportBatch.created_by == identity.user_id)
    total = await db.scalar(select(func.count()).select_from(ImportBatch).where(*filters))
    batches = await db.scalars(
        select(ImportBatch)
        .where(*filters)
        .order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = []
    for batch in batches:
        items.append(
            {
                "batch_id": batch.id,
                "trace_id": batch.trace_id,
                "status": batch.discovery_status.value,
                "execution_status": batch.execution_status.value,
                "created_at": batch.created_at,
                "discovered": batch.discovered_count,
                "new": batch.created_count,
                "skipped": batch.duplicate_skipped_count,
                "restricted": batch.restricted_count,
                "counts": await batch_counts(db, batch),
                "reason": batch.error_summary.get("reason") if batch.error_summary else None,
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


async def delete_cancelled_batch(
    db: AsyncSession, batch_id: uuid.UUID, *, identity: Identity
) -> dict[str, object]:
    """轻量删除已取消的组卷网采集批次记录及其清单条目。

    采集批次只是发现与调度记录，删除时解绑关联的导入任务（batch_id 置空），
    绝不阻断或删除任何已创建的导入任务、试卷或题目；仅清理发现阶段遗留的纯空占位试卷。
    仅允许创建者或管理员删除；批次必须已处于取消终态（发现已取消或执行已取消，
    且不存在进行中的发现或执行）。
    """

    batch = await db.scalar(
        select(ImportBatch)
        .where(ImportBatch.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if batch is None or batch.source != "zjw":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "ZJW batch not found")
    if identity.role is not UserRole.admin and batch.created_by != identity.user_id:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the batch creator or an administrator may delete this batch",
        )
    active_discovery = batch.discovery_status in {
        ImportBatchDiscoveryStatus.pending,
        ImportBatchDiscoveryStatus.running,
        ImportBatchDiscoveryStatus.paused,
    }
    active_execution = batch.execution_status in {
        ImportBatchExecutionStatus.running,
        ImportBatchExecutionStatus.paused,
    }
    is_cancelled = (
        batch.discovery_status is ImportBatchDiscoveryStatus.cancelled
        or batch.execution_status is ImportBatchExecutionStatus.cancelled
    )
    if active_discovery or active_execution or not is_cancelled:
        raise BusinessError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Only cancelled batches can be deleted",
        )

    # 取消批次先提交终态，再通知活动任务。不能在这两步之间拆掉任务的清单。
    # 其他清理路径可能先锁任务后锁批次；这里不反向等待，遇到在用任务直接拒绝。
    statuses = (await db.scalars(
        select(ImportJob.status).where(ImportJob.batch_id == batch_id)
        .with_for_update(skip_locked=True)
    )).all()
    total = await db.scalar(select(func.count()).select_from(ImportJob).where(ImportJob.batch_id == batch_id))
    busy = total - len(statuses) + sum(status in ACTIVE_IMPORT_JOB_STATUSES for status in statuses)
    if busy:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE, "Batch jobs are still active or locked",
            details={"reason": "batch_has_active_jobs", "job_count": busy},
        )

    item_rows = (
        await db.execute(
            select(ImportBatchItem.id, ImportBatchItem.paper_id).where(
                ImportBatchItem.batch_id == batch_id
            )
        )
    ).all()
    deleted_items = len(item_rows)
    candidate_paper_ids = sorted(
        {row.paper_id for row in item_rows if row.paper_id is not None},
        key=str,
    )

    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, batch))
    with trace_context(trace_id):
        detached_result = await db.execute(
            update(ImportJob)
            .where(ImportJob.batch_id == batch_id)
            .values(
                batch_id=None,
                detached_batch_creator_id=case(
                    (ImportJob.job_type == ImportJobType.initial_import, literal(batch.created_by, type_=Uuid())),
                ),
            )
        )
        detached_jobs = detached_result.rowcount or 0

        await db.delete(batch)
        await db.flush()

        deleted_papers = 0
        for paper_id in candidate_paper_ids:
            paper = await db.get(Paper, paper_id, with_for_update=True)
            if paper is None or paper.standard_file_id is not None:
                continue
            has_job = await db.scalar(
                select(ImportJob.id).where(ImportJob.paper_id == paper_id).limit(1)
            )
            if has_job is not None:
                continue
            has_question = await db.scalar(
                select(PaperQuestion.id).where(PaperQuestion.paper_id == paper_id).limit(1)
            )
            if has_question is not None:
                continue
            has_item = await db.scalar(
                select(ImportBatchItem.id).where(ImportBatchItem.paper_id == paper_id).limit(1)
            )
            if has_item is not None:
                continue
            paper.current_result_job_id = None
            paper.created_by_job_id = None
            await db.flush()
            await db.delete(paper)
            await db.flush()
            deleted_papers += 1

        summary = {
            "batch_id": str(batch_id),
            "deleted_batches": 1,
            "deleted_items": deleted_items,
            "detached_jobs": detached_jobs,
            "deleted_papers": deleted_papers,
        }
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch_id,
            action="import.zjw_batch_deleted",
            actor=identity,
            evidence=summary,
        )
        await db.commit()
        return summary
