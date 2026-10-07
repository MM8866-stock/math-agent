"""单题修复的 outbox 派发与恢复；不自动重试失败的模型调用。"""

import logging
import uuid

from app.database import SyncSessionLocal
from app.services.questions.regeneration import recoverable_requests, run_regeneration
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)


def dispatch_regeneration(candidate_id, generation_id):
    try:
        regenerate_question.delay(str(candidate_id), generation_id)
        return True
    except Exception:
        logger.warning(
            "Repair dispatch deferred to outbox reconciliation",
            extra={"candidate_id": str(candidate_id)},
        )
        return False


@celery_app.task(name="app.tasks.regenerate_question", acks_late=True)
def regenerate_question(candidate_id, generation_id):
    with SyncSessionLocal() as db:
        return run_regeneration(db, uuid.UUID(candidate_id), generation_id)


@celery_app.task(name="app.tasks.reconcile_question_regenerations")
def reconcile_question_regenerations():
    with SyncSessionLocal() as db:
        queued = recoverable_requests(db)
    return {
        "dispatched": sum(
            dispatch_regeneration(candidate_id, generation_id)
            for candidate_id, generation_id in queued
        )
    }
