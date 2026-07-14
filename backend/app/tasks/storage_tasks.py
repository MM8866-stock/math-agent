"""导入存储孤儿文件的周期对账任务。"""

from app.config import settings
from app.database import get_sync_session
from app.services.imports.storage_reconciliation import reconcile_import_storage
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.reconcile_import_storage")
def reconcile_import_storage_task() -> dict:
    """清理超过宽限期且无数据库引用的导入存储文件。"""

    with get_sync_session() as session:
        result = reconcile_import_storage(
            session,
            grace_seconds=settings.IMPORT_STORAGE_RECONCILE_GRACE_SECONDS,
        )
    return {
        "removed_count": len(result.removed_names),
        "protected_count": result.protected_count,
        "ignored_count": result.ignored_count,
    }
