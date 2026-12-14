"""组卷网后台按日配额自动慢补解析定时任务。"""

from __future__ import annotations

from app.database import SyncSessionLocal
from app.services.zjw.solution_backfill import run_backfill_tick
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.tick_zjw_solution_backfill", ignore_result=True)
def tick_zjw_solution_backfill_task() -> dict[str, object]:
    """每 30 秒检查一次开关、熔断、间隔与单日配额，条件满足时仅补 1 道题。"""
    with SyncSessionLocal() as session:
        return run_backfill_tick(session)
