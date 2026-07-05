"""Helpers for ZJW source-question refresh versioning."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.zjw_source_question import ZjwSourceQuestion


async def prepare_next_source_question_version(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
) -> int:
    """Deactivate current source-question rows and return the next version."""

    result = await db.execute(
        select(func.max(ZjwSourceQuestion.source_version)).where(
            ZjwSourceQuestion.tenant_id == tenant_id,
            ZjwSourceQuestion.paper_id == paper_id,
        )
    )
    max_version = result.scalar_one_or_none() or 0
    await db.execute(
        update(ZjwSourceQuestion)
        .where(
            ZjwSourceQuestion.tenant_id == tenant_id,
            ZjwSourceQuestion.paper_id == paper_id,
            ZjwSourceQuestion.is_current.is_(True),
        )
        .values(is_current=False)
    )
    await db.flush()
    return max_version + 1
