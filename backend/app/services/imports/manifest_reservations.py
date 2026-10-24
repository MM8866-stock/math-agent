"""ZJW 清单占位的有效性与取消发现后的受控释放。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import and_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement

from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
)


def unexecuted_cancelled_discovery_item_clause() -> ColumnElement[bool]:
    """仅确认从未执行的取消发现项失效；未知/矛盾历史一律保留占位。

    除项本身没有 job 外，父批次必须是 ZJW、发现已取消、执行仍 idle、
    从未开始且没有任何真实 batch job。不能用 cancel_requested 代替终态，
    也不能把已运行/暂停、排队中或带 job 的项当作空占位。
    EXISTS 保留缺少父行时的保守语义，不在 Paper 锁内额外锁其他批次或 job。
    """
    has_batch_job = (
        select(ImportJob.id)
        .where(ImportJob.batch_id == ImportBatch.id)
        .correlate(ImportBatch)
        .exists()
    )
    cancelled_unstarted_batch = (
        select(ImportBatch.id)
        .where(
            ImportBatch.id == ImportBatchItem.batch_id,
            ImportBatch.source == "zjw",
            ImportBatch.discovery_status == ImportBatchDiscoveryStatus.cancelled,
            ImportBatch.execution_status == ImportBatchExecutionStatus.idle,
            ImportBatch.started_at.is_(None),
            ~has_batch_job,
        )
        .correlate(ImportBatchItem)
        .exists()
    )
    return and_(
        ImportBatchItem.status == ImportBatchItemStatus.discovered,
        ImportBatchItem.job_id.is_(None),
        cancelled_unstarted_batch,
    )


def zjw_item_blocks_admission_clause() -> ColumnElement[bool]:
    """原有 discovered/queued/running 占位，仅减去已证实失效的发现旧项。"""
    return and_(
        ImportBatchItem.status.in_((
            ImportBatchItemStatus.discovered,
            ImportBatchItemStatus.queued,
            ImportBatchItemStatus.running,
        )),
        ~unexecuted_cancelled_discovery_item_clause(),
    )


def release_unexecuted_cancelled_discovery_items(
    session: Session, batch_id: uuid.UUID,
) -> int:
    """在调用方事务中取消一个批次的失效占位；可幂等重放，不提交或派发。

    调用方须先持有该 batch 行锁（终态 UPDATE 也持锁），且不能持有其他
    Paper/job 锁后再来取 batch 锁。先 flush 终态，随后 batch→item 更新，
    与发现落项、执行控制的锁序一致。SQL 再核对完整规则，可供受控历史修复
    复用；不会扫描其他批次、触碰 job/Paper 或改写发现统计。
    """
    session.flush()
    result = session.execute(
        update(ImportBatchItem)
        .where(
            ImportBatchItem.batch_id == batch_id,
            unexecuted_cancelled_discovery_item_clause(),
        )
        .values(
            status=ImportBatchItemStatus.cancelled,
            updated_at=datetime.now(timezone.utc),
            version=ImportBatchItem.version + 1,
        )
        .execution_options(synchronize_session="fetch")
    )
    return result.rowcount
