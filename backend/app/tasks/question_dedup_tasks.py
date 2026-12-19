"""正式题自动查重归并后台任务与 Celery Beat 周期巡检入口。"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.orm import Session

from app.database import sync_engine
from app.services.questions.deduplication.service import (
    execute_run,
    get_or_create_config,
    reconcile_runs_and_stale_cases,
    start_run,
)
from app.tasks.celery_app import celery_app
from app.utils.errors import BusinessError

logger = logging.getLogger(__name__)


@celery_app.task(name="app.tasks.run_question_dedup", acks_late=True, ignore_result=True)
def run_question_dedup_task(run_id: str) -> dict:
    uid = uuid.UUID(run_id)
    with Session(sync_engine) as db:
        run = execute_run(db, run_id=uid)
        return {
            "run_id": str(run.id),
            "mode": run.mode,
            "status": run.status,
            "archived_questions": run.archived_questions,
        }


@celery_app.task(name="app.tasks.tick_question_dedup_patrol", acks_late=False, ignore_result=True)
def tick_question_dedup_patrol() -> dict:
    """每 120 秒执行：回收超时租约、清理过期冲突单；若已开启巡检则自动执行一轮。"""
    with Session(sync_engine) as db:
        reconciled = reconcile_runs_and_stale_cases(db)
        cfg = get_or_create_config(db)
        if not cfg.patrol_enabled:
            db.commit()
            return {"status": "idle", **reconciled}
        try:
            run = start_run(db, mode="patrol", triggered_by=None)
            db.commit()
        except BusinessError:
            db.rollback()
            return {"status": "busy", **reconciled}

        done = execute_run(db, run_id=run.id)
        return {
            "status": done.status,
            "run_id": str(done.id),
            "archived_questions": done.archived_questions,
            **reconciled,
        }
