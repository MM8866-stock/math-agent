"""分类服务的大模型响应解析函数。"""

import json
import re
from typing import Any

from app.services.classification.errors import ClassificationError


def parse_json_object(raw: str) -> dict[str, Any]:
    """从大模型输出中解析 JSON 对象。

    参数:
        raw: 大模型返回的原始文本。

    返回:
        解析后的 JSON 对象。

    异常:
        json.JSONDecodeError: 文本中没有可解析的 JSON 对象。
    """

    cleaned = re.sub(r"```json\s*", "", raw)
    cleaned = re.sub(r"```\s*", "", cleaned).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", cleaned, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def parse_batch_features(data: Any, expected_ids: set[str]) -> dict[str, dict[str, Any]]:
    """解析批量分类输出并校验草稿编号完整性。

    参数:
        data: 大模型返回的批量分类 JSON。
        expected_ids: 本次请求期望返回的草稿编号集合。

    返回:
        以草稿编号字符串为键的分类特征字典。

    异常:
        ClassificationError: 输出缺少数组、返回未知编号、重复编号或漏掉题目。
    """

    if len(expected_ids) == 1 and isinstance(data, dict) and "primary_topic" in data:
        draft_id = next(iter(expected_ids))
        return {draft_id: {**data, "draft_id": draft_id}}
    items = None
    if isinstance(data, dict):
        for key in ("items", "results", "data"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    elif isinstance(data, list):
        items = data
    if not isinstance(items, list):
        raise ClassificationError("batch classification output missing items array")
    by_id: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        draft_id = str(item.get("draft_id") or "").strip()
        if draft_id not in expected_ids:
            raise ClassificationError(f"batch classification returned unknown draft_id: {draft_id}")
        if draft_id in by_id:
            raise ClassificationError(f"batch classification returned duplicate draft_id: {draft_id}")
        by_id[draft_id] = item
    missing = expected_ids - set(by_id)
    if missing:
        raise ClassificationError(f"batch classification missing draft_id: {', '.join(sorted(missing))}")
    return by_id
