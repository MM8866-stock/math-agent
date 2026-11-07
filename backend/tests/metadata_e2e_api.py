"""E2E 专用 API 启动器：只在测试环境把元数据任务路由到专用队列后启动 uvicorn。

普通与元数据 E2E 均由 supervisor 的受控 backend bootstrap 启动。
保留的独立入口也必须持有同一 live grant；本模块不接收裸环境旁路，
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
    """要求受控归属、ENV=testing、显式 reset 授权及精确队列；不要求鉴权旁路。"""

    sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))
    from e2e_backend import require_backend_context
    grant = require_backend_context()
    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("metadata E2E API launcher requires ENV=testing")
    if os.environ.get("E2E_ALLOW_RESET") != "1":
        raise RuntimeError("metadata E2E API launcher requires explicit E2E_ALLOW_RESET=1")
    queue = os.environ.get("E2E_METADATA_QUEUE", "").strip()
    if queue != grant["queue"]:
        raise RuntimeError("metadata E2E API launcher requires the exact run-owned queue")
    return queue


def configure_metadata_queue(queue: str) -> dict[str, dict[str, str]]:
    """把元数据任务路由到专用队列；返回生效后的路由表便于测试断言。"""

    sys.path.insert(0, str(BACKEND_ROOT.parent / "scripts"))
    from e2e_backend import require_backend_context, _queue_configuration
    grant = require_backend_context()
    if queue != grant["queue"]:
        raise RuntimeError("metadata queue is not owned by this exact run")
    return _queue_configuration(grant).conf.task_routes


def main() -> int:
    queue = _require_testing_environment()
    configure_metadata_queue(queue)
    port = int(os.environ.get("E2E_API_PORT", "8000"))

    if port != 8000:
        raise RuntimeError("E2E API must use its exact granted port")
    from e2e_backend import run_api
    run_api()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
