"""文件导入三阶段状态构造和重试起点规范化。"""

from app.services.files.constants import RETRY_FROM_ALIASES

MINERU_EXTERNAL_CALL_STARTED_KEY = "external_call_started"
MINERU_BATCH_ID_KEY = "mineru_batch_id"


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


def mark_mineru_external_call_started(
    stages: object,
    *,
    batch_id: str,
) -> dict[str, dict[str, object]]:
    """在三阶段载荷中记录 MinerU 外部调用已经创建。

    参数:
        stages: 当前 processing_tasks.stages 载荷。
        batch_id: MinerU 返回的批次编号。

    返回:
        带有外部调用标记和 batch_id 的新 stages 字典。
    """

    normalized = _normalize_stage_payload(stages)
    mineru_stage = dict(normalized.get("mineru") or {})
    mineru_stage[MINERU_EXTERNAL_CALL_STARTED_KEY] = True
    mineru_stage[MINERU_BATCH_ID_KEY] = batch_id
    normalized["mineru"] = mineru_stage
    return normalized


def has_mineru_external_call_started(stages: object) -> bool:
    """判断 stages 是否已经记录真实或 mock MinerU 批次编号。"""

    if not isinstance(stages, dict):
        return False
    mineru_stage = stages.get("mineru")
    if not isinstance(mineru_stage, dict):
        return False

    flag = mineru_stage.get(MINERU_EXTERNAL_CALL_STARTED_KEY)
    if isinstance(flag, bool) and flag:
        return True
    if isinstance(flag, str) and flag.lower() in {"1", "true", "yes"}:
        return True

    return bool(str(mineru_stage.get(MINERU_BATCH_ID_KEY) or "").strip())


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


def _normalize_stage_payload(stages: object) -> dict[str, dict[str, object]]:
    if not isinstance(stages, dict):
        return stage_template()
    normalized = dict(stages)
    for step, default_entry in stage_template().items():
        entry = normalized.get(step)
        if isinstance(entry, dict):
            normalized[step] = dict(entry)
        else:
            normalized[step] = dict(default_entry)
    return normalized
