"""E2E 专用 API 启动器：只在测试环境把元数据任务路由到专用队列后启动 uvicorn。

普通 E2E 仍走 `python -m uvicorn app.main:app`；只有 `E2E_METADATA_ANALYSIS=1` 时
`frontend/tests/e2e/global-setup.ts` 才使用本模块。这里只在本进程内改写路由表，
不修改 `app/tasks/celery_app.py` 的默认配置，也不新增任何生产可用的旁路开关。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

E2E_DATABASE_NAME = "questionbank_e2e"
# 元数据执行任务与它的对账任务都必须落在专用队列上，避免普通应用 worker 误消费。
DEDICATED_TASK_ROUTES = (
    "app.tasks.execute_metadata_run",
    "app.tasks.reconcile_metadata_runs",
)


def _require_testing_environment() -> str:
    """拒绝在非测试环境启动：没有 ENV=testing、AUTH_BYPASS_FOR_TEST=1 与专用队列就直接失败。"""

    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("metadata E2E API launcher requires ENV=testing")
    if os.environ.get("AUTH_BYPASS_FOR_TEST") != "1":
        raise RuntimeError("metadata E2E API launcher requires AUTH_BYPASS_FOR_TEST=1")
    queue = os.environ.get("E2E_METADATA_QUEUE", "").strip()
    if not queue:
        raise RuntimeError("metadata E2E API launcher requires E2E_METADATA_QUEUE")
    return queue


def configure_metadata_queue(queue: str) -> dict[str, dict[str, str]]:
    """把元数据任务路由到专用队列；返回生效后的路由表便于测试断言。"""

    from app.tasks.celery_app import celery_app

    routes = dict(celery_app.conf.task_routes or {})
    for task_name in DEDICATED_TASK_ROUTES:
        routes[task_name] = {"queue": queue}
    celery_app.conf.task_routes = routes
    return routes


def main() -> int:
    queue = _require_testing_environment()
    configure_metadata_queue(queue)
    port = int(os.environ.get("E2E_API_PORT", "8000"))

    import uvicorn

    from app.main import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
