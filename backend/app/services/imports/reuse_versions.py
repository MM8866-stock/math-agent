"""裁剪后复用版本。缺省只用于新建，不用于解释历史任务。"""
from collections.abc import Mapping

from app.utils.errors import BusinessError, ErrorCode

REUSE_POLICY = "whole-mineru-reuse-v1"
REUSE_VERSION = "confirmed-spans-v1"  # 已退役：仅用于解释历史结果，执行入口统一拒绝
BLOCK_FIELDS_VERSION = "confirmed-block-fields-v2"
REUSE_VERSIONS = frozenset({REUSE_VERSION, BLOCK_FIELDS_VERSION})


def reuse_extraction_version(inputs: object) -> str | None:
    """有复用标记就严格解释；未知/不完整标记不能掉入任一旧路径。"""
    if not isinstance(inputs, Mapping):
        return None
    if "reuse_policy" not in inputs and "reuse_extraction_version" not in inputs:
        return None
    version = inputs.get("reuse_extraction_version")
    if (
        inputs.get("pipeline_version") != "mineru-region-v1"
        or inputs.get("reuse_policy") != REUSE_POLICY
        or not isinstance(version, str)
        or version not in REUSE_VERSIONS
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "整卷复用提取版本不受支持，请显式选择当前流程重新处理")
    return version


def block_fields_enabled(inputs: object) -> bool:
    return reuse_extraction_version(inputs) == BLOCK_FIELDS_VERSION


def reuse_enabled(inputs: object) -> bool:
    return reuse_extraction_version(inputs) is not None
