"""组卷网导入全库有界并发（上限 3 份）。只在短事务内争用准入锁，跨阶段由任务状态占位。"""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import ImportJob, ImportJobStage, ImportJobStatus
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.zjw import source_gate

ZJW_IMPORT_MAX_CONCURRENCY = 3
_ZJW_ADMISSION_LOCK = int.from_bytes(b"ZJW-ADM3", "big")


def admit_zjw_import(
    db: Session,
    inputs: dict,
    *,
    job: ImportJob | None = None,
    limit: int = ZJW_IMPORT_MAX_CONCURRENCY,
) -> bool:
    """调用者已锁本批次或本任务，直到建单或 queued → running 提交才释放准入锁。

    解析版与普通版组卷网导入统一共享全库 3 并发上限：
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
    max_concurrency = max(1, int(limit))
    zjw_predicate = ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_ZJW_QUESTION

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
