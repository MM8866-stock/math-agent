"""Recover stale processing tasks after service or worker restart."""

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.file import File, ParseStatus
from app.models.processing_task import ProcessingTask, TaskStatus

INTERRUPTED_ERROR_CODE = "PIPELINE_INTERRUPTED"
INTERRUPTED_ERROR_MESSAGE = "任务在服务重启期间中断，请重新上传或重试解析。"


def mark_interrupted_processing_tasks(session: Session) -> int:
    """Fail running tasks left behind by a previous worker process.

    The MVP runs local Celery workers without durable task re-attachment. When a
    worker starts, any DB task still marked running was owned by a previous
    worker process. Marking it failed avoids a permanently stuck progress bar.
    Queued tasks are intentionally left alone because the new worker can still
    consume them from Redis.
    """
    # worker 启动时扫出“仍在 running 但没有完成时间”的任务，说明它们归属上一个进程。
    tasks = list(
        session.execute(
            select(ProcessingTask).where(
                ProcessingTask.status == TaskStatus.running,
                ProcessingTask.finished_at.is_(None),
            )
        ).scalars()
    )
    now = datetime.now(timezone.utc)
    for task in tasks:
        # 统一落成 failed，让前端轮询能结束，并给用户明确的重试提示。
        task.status = TaskStatus.failed
        task.error_code = INTERRUPTED_ERROR_CODE
        task.error_message = INTERRUPTED_ERROR_MESSAGE
        task.finished_at = now
        file = session.get(File, task.file_id)
        if file and file.parse_status not in {
            ParseStatus.review_pending,
            ParseStatus.published,
            ParseStatus.failed,
        }:
            # 已进入审核或已发布的文件不回退；其他中间态跟随任务标记为解析失败。
            file.parse_status = ParseStatus.failed
            file.error_code = INTERRUPTED_ERROR_CODE
            file.error_message = INTERRUPTED_ERROR_MESSAGE
    session.commit()
    return len(tasks)
