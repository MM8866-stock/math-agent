"""仅以 job_id 驱动的 Celery 导入入口。"""

import uuid

from app.database import SyncSessionLocal
from app.tasks.celery_app import celery_app
from app.tasks.import_pipeline.dispatcher import run_import_job


@celery_app.task(name="app.tasks.dispatch_import_job")
def dispatch_import_job(job_id: str):
    with SyncSessionLocal() as session:
        queue_next = run_import_job(session, uuid.UUID(job_id))
    if queue_next:
        dispatch_import_job.delay(job_id)
