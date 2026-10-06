"""组卷网发现批次的状态投影与可见性。

HTTP 与 RPC 共用同一份投影：批次的字段一旦分叉，两端就会给出不同的状态，
前端轮询到的进度和 RPC 客户端看到的进度会对不上。可见性规则也在这里唯一实现。
"""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity, UserRole
from app.models import ImportBatch
from app.utils.errors import BusinessError, ErrorCode

# 发现仍在推进的状态；不在这三个里的批次已经终态，取消没有意义。
ACTIVE_DISCOVERY_STATUSES = frozenset({"pending", "running", "paused"})


def batch_view(batch: ImportBatch, *, dispatch_pending: bool = False) -> dict[str, object]:
    """把批次行投影成接口层字段；`reason` 取自 error_summary。"""

    reason = batch.error_summary.get("reason") if batch.error_summary else None
    return {
        "batch_id": batch.id,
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
