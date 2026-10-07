"""组卷网发现批次的状态投影与可见性。

HTTP 与 RPC 共用同一份投影：批次的字段一旦分叉，两端就会给出不同的状态，
前端轮询到的进度和 RPC 客户端看到的进度会对不上。可见性规则也在这里唯一实现。
"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity, UserRole
from app.models import ImportBatch, ImportBatchDiscoveryStatus
from app.services.audit import append_audit_event
from app.utils.errors import BusinessError, ErrorCode

# 发现仍在推进的状态；不在这三个里的批次已经终态，取消没有意义。
ACTIVE_DISCOVERY_STATUSES = frozenset({"pending", "running", "paused"})


def batch_view(batch: ImportBatch, *, dispatch_pending: bool = False) -> dict[str, object]:
    """把批次行投影成接口层字段；`reason` 取自 error_summary。"""

    reason = batch.error_summary.get("reason") if batch.error_summary else None
    return {
        "batch_id": batch.id,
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

    `paused` 与 `pending`/`running` 分支不同：暂停中的批次直接转终态 `cancelled`，
    运行中的只置 `cancel_requested`，由发现任务自己收尾。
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
    now = datetime.now(timezone.utc)
    if row.discovery_status is ImportBatchDiscoveryStatus.paused:
        batch = await db.scalar(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_status == ImportBatchDiscoveryStatus.paused,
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
            await append_audit_event(
                db,
                entity_type="import_batch",
                entity_id=batch_id,
                action="import.zjw_discovery_cancelled",
                actor=identity,
                reason="cancel_requested",
                evidence={"previous_status": "paused", "completed_at": now},
            )
    else:
        batch = await db.scalar(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_status.in_({
                    ImportBatchDiscoveryStatus.pending,
                    ImportBatchDiscoveryStatus.running,
                }),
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
