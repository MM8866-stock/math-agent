"""初次导入的授权来源：在批次内只认当前批次，解绑后只认服务器存下的原创建者。"""

import uuid

from sqlalchemy import and_, or_

from app.models import ImportBatch, ImportJob, ImportJobType


def job_creator_id(job: ImportJob, batch: ImportBatch | None) -> uuid.UUID | None:
    batch_id = getattr(job, "batch_id", None)
    if batch_id is not None:
        return batch.created_by if batch is not None and getattr(batch, "id", batch_id) == batch_id else None
    if job.job_type != ImportJobType.initial_import:
        return None
    return getattr(job, "detached_batch_creator_id", None)


def initial_job_creator_clause(user_id: uuid.UUID):
    """用于已按 batch_id 外联 ImportBatch 的列表和审核队列，与逐项鉴权同源。"""
    return and_(
        ImportJob.job_type == ImportJobType.initial_import,
        or_(
            ImportBatch.created_by == user_id,
            and_(ImportJob.batch_id.is_(None), ImportJob.detached_batch_creator_id == user_id),
        ),
    )
