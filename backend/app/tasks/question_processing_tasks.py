"""初加工后台入口与持久待办对账；broker 故障不改变发布/请求结果。"""

import asyncio
import logging
import uuid

from sqlalchemy import select, or_

from app.models.question_processing import QuestionProcessingRun
from app.services.question_processing import jobs
from app.services.question_processing.pipeline import execute_run
from app.tasks.celery_app import celery_app
from app.tasks.question_metadata_tasks import _run_in_session
from app.utils.tracing import trace_context

logger = logging.getLogger(__name__)


def try_dispatch(run_id, trace_id=None):
    try:
        with trace_context(trace_id, stage="question.processing.dispatch"):
            dispatch_processing_run.delay(str(run_id))
        return True
    except Exception:
        logger.warning("question processing dispatch pending", extra={"run_id": str(run_id)})
        return False


@celery_app.task(name="app.tasks.execute_question_processing", acks_late=False)
def dispatch_processing_run(run_id):
    return asyncio.run(_run_in_session(lambda db: execute_run(db, run_id=uuid.UUID(run_id))))


async def reconcile(db):
    runs = (await db.scalars(select(QuestionProcessingRun).where(or_(
        QuestionProcessingRun.status == "queued",
        (QuestionProcessingRun.status == "running") & (QuestionProcessingRun.lease_expires_at <= jobs.now())
    )).order_by(QuestionProcessingRun.created_at).limit(20))).all()
    return sum(try_dispatch(run.id, run.trace_id) for run in runs)


@celery_app.task(name="app.tasks.reconcile_question_processing")
def reconcile_processing_runs():
    return asyncio.run(_run_in_session(reconcile))
