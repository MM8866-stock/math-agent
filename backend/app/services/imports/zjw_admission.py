"""组卷网解析版全库串行。只在短事务内争用准入锁，跨阶段由任务状态占位。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ImportJob, ImportJobStatus
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION


_ANNOTATED_LOCK = int.from_bytes(b"ZJW-ANN1", "big")


def admit_annotated_import(db: Session, inputs: dict, *, job: ImportJob | None = None) -> bool:
    """调用者已锁本批次或本任务，直到建单或 queued → running 提交才释放准入锁。

    清单遇到其他已排队/执行中的解析卷时保持条目 queued，不创建任务或消耗重试。
    重解析等入口可能直接创建 queued 任务，故 Worker 也要在执行前竞争同一名额。
    已执行的任务从采集到分流持续占位，终态自然释放，失联由既有租约对账恢复。
    """
    if inputs.get("pipeline_version") != PIPELINE_ZJW_QUESTION or inputs.get("source_edition") != "annotated":
        return True
    resuming = job is not None and job.status == ImportJobStatus.running
    if not resuming and not db.scalar(select(func.pg_try_advisory_xact_lock(_ANNOTATED_LOCK))):
        return False

    # 单独发 SELECT，取得锁后以新的 READ COMMITTED 快照观察前一事务的提交。
    # 不锁任何其他任务行，避免与取消、清单重试及派发形成反向等待。
    statuses = (ImportJobStatus.queued, ImportJobStatus.running) if job is None else (ImportJobStatus.running,)
    owner = db.scalar(select(ImportJob.id).where(
        ImportJob.status.in_(statuses),
        ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_ZJW_QUESTION,
        ImportJob.stage_inputs["source_edition"].astext == "annotated",
    ).order_by(ImportJob.created_at, ImportJob.id).limit(1))
    if owner is not None:
        # 升级前并行遗留的多个 running 在重投时只推进最早一卷，不能互相等待。
        return job is not None and owner == job.id
    if job is not None:
        job.status = ImportJobStatus.running
    return True
