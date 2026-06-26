"""文件导入批次的查询和创建逻辑。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.import_batch import ImportBatch
from app.utils.errors import BusinessError, ErrorCode


async def get_or_create_import_batch(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    batch_id: uuid.UUID | None,
    batch_name: str | None,
) -> ImportBatch | None:
    """按请求信息查找或创建导入批次。

    参数:
        db: 异步数据库会话。
        tenant_id: 当前租户编号。
        user_id: 当前用户编号。
        batch_id: 前端指定的已有批次编号。
        batch_name: 前端指定的批次名称。

    返回:
        命中的或新建的导入批次；未指定批次信息时返回 None。

    异常:
        BusinessError: 指定批次不存在或不属于当前租户用户。
    """

    normalized_name = batch_name.strip() if batch_name else None
    if batch_id:
        batch = await db.get(ImportBatch, batch_id)
        if not batch or batch.tenant_id != tenant_id or batch.user_id != user_id:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"Import batch {batch_id} not found")
        if normalized_name and normalized_name != batch.name:
            batch.name = normalized_name
            batch.updated_at = datetime.now(timezone.utc)
        return batch

    if not normalized_name:
        return None

    result = await db.execute(
        select(ImportBatch)
        .where(
            ImportBatch.tenant_id == tenant_id,
            ImportBatch.user_id == user_id,
            ImportBatch.name == normalized_name,
        )
        .order_by(ImportBatch.updated_at.desc())
        .limit(1)
    )
    batch = result.scalar_one_or_none()
    if batch:
        return batch

    batch = ImportBatch(tenant_id=tenant_id, user_id=user_id, name=normalized_name)
    db.add(batch)
    await db.flush()
    return batch
