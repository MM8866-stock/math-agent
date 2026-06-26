"""文件导入三阶段状态构造和重试起点规范化。"""

from app.services.files.constants import RETRY_FROM_ALIASES


def stage_template() -> dict[str, dict[str, object]]:
    """构造导入流水线三阶段的初始进度快照。

    返回:
        以 mineru、split、classify 为键的阶段状态字典。
    """

    # 三阶段任务的前端展示数据源：每个文件上传/重试都会带一份独立进度快照。
    return {
        "mineru": {
            "status": "queued",
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        },
        "split": {
            "status": "queued",
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        },
        "classify": {
            "status": "queued",
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        },
    }


def normalize_retry_from(retry_from: str | None) -> str | None:
    """把历史状态名或前端别名规范为可调度阶段名。

    参数:
        retry_from: 前端传入的重试起点，可能是旧状态名或阶段名。

    返回:
        mineru、split、classify 之一；无输入时返回 None。
    """

    if not retry_from:
        return None
    return RETRY_FROM_ALIASES.get(retry_from, retry_from)


def build_retry_stages(retry_from: str | None) -> dict[str, dict[str, object]]:
    """按重试起点构造阶段进度快照。

    参数:
        retry_from: 重试起点阶段，None 表示从完整流水线开始。

    返回:
        前置阶段已补齐为成功状态的三阶段进度字典。
    """

    stages = stage_template()
    # 从后置阶段重试时，前置阶段必须在进度模型里显式标记成功，
    # 否则调度器和前端都会把文件误判为还需要重跑 MinerU。
    if retry_from == "split":
        stages["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
    elif retry_from == "classify":
        stages["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
        stages["split"] = {
            "status": "succeeded",
            "progress": 1.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
    return stages
