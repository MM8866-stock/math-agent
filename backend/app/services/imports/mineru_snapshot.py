"""整卷解析的安全配置引用与重放指纹，不保存服务凭证。"""

from __future__ import annotations

import hashlib
import json

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode

MINERU_CONTRACT = "mineru-layout-3.4.4-v1"
_SERVICE_FIELDS = (
    "config_ref",
    "config_revision",
    "request_parameters",
    "artifact_schema_version",
    "parser_version",
)
# max_submits 是上传预占上限。max_polls 是 poll_result 的启动次数，
# 不是 MinerUClient.poll_result 内部的 HTTP 轮询次数。
_BUDGET_FIELDS = ("max_submits", "max_polls")


def canonical_hash(value: object) -> str:
    """对值做规范化 JSON 序列化后计算 SHA-256，用于稳定比较快照。"""
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    ).hexdigest()


def _positive_budget(value: object) -> int | None:
    if type(value) is int and value > 0:
        return value
    return None


def _request_snapshot() -> dict:
    """当前服务与请求参数，不含会随 settings 变化的次数预算。"""

    parameters = {"is_ocr": True, "model_version": settings.MINERU_MODEL_VERSION}
    return {
        "config_ref": "application_mineru",
        "config_revision": canonical_hash(
            {"endpoint": settings.MINERU_BASE_URL.rstrip("/"), "parameters": parameters}
        ),
        "request_parameters": parameters,
        "artifact_schema_version": MINERU_CONTRACT,
        "parser_version": None,  # 请求的模型名不冒充服务实际解析器版本。
    }


def mineru_config_snapshot() -> dict:
    """新建任务时采样服务参数，并冻结当时的上传/轮询预算。"""

    submits = _positive_budget(settings.MINERU_MAX_SUBMITS)
    polls = _positive_budget(settings.MINERU_MAX_POLLS)
    if submits is None or polls is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "MinerU 冻结预算必须是正整数")
    return {**_request_snapshot(), "max_submits": submits, "max_polls": polls}


def require_mineru_snapshot(value: object) -> dict:
    """核对服务与请求参数，并原样返回历史预算。

    不读取 settings 的次数去补齐或覆盖快照。缺预算、非正整数都拒绝。
    """

    if not isinstance(value, dict):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "整卷 MinerU 配置与冻结版本不符，请显式重新处理；未自动切换服务",
        )
    expected = _request_snapshot()
    for key in _SERVICE_FIELDS:
        if value.get(key) != expected[key]:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "整卷 MinerU 配置与冻结版本不符，请显式重新处理；未自动切换服务",
            )
    for key in _BUDGET_FIELDS:
        if _positive_budget(value.get(key)) is None:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "整卷 MinerU 冻结预算无效，请显式重新处理；未改写历史预算",
            )
    if set(value) != set(_SERVICE_FIELDS) | set(_BUDGET_FIELDS):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "整卷 MinerU 配置与冻结版本不符，请显式重新处理；未自动切换服务",
        )
    return value


def frozen_mineru_limits(value: object) -> tuple[int, int]:
    """返回快照中的上传预占上限和 poll_result 启动上限。"""

    snapshot = require_mineru_snapshot(value)
    return snapshot["max_submits"], snapshot["max_polls"]


def mineru_fingerprint(source_sha256: str, snapshot: dict) -> str:
    """由源文件哈希与 MinerU 配置快照计算指纹，用于判断产物能否复用。"""
    return canonical_hash({"source_sha256": source_sha256, "mineru_config": snapshot})
