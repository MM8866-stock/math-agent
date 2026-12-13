"""结构化选项身份与题干配图关联；兼容真正的旧字符串及 key 选项。"""
from __future__ import annotations

from app.utils.errors import BusinessError, ErrorCode

OPTION_LABELS = frozenset("ABCDEFGH")


def structured_option_entries(options_json: object) -> list[dict] | None:
    """展示读取显式 label 条目，非法身份保留待核对，不按位置猜标签。"""
    value = options_json.get("options") if isinstance(options_json, dict) else options_json
    if not isinstance(value, list) or not value or not all(isinstance(item, dict) for item in value):
        return None
    # 历史 key 格式继续走旧文字展示分支。
    if all("label" not in item and "key" in item for item in value):
        return None
    return [{"label": item.get("label") if isinstance(item.get("label"), str) else None,
             "text": item.get("text") if isinstance(item.get("text"), str) else ""}
            for item in value]


def assert_option_identity(options_json: object) -> None:
    """写入/发布校验：结构化标签必须 A—H、唯一，文本必须是字符串。"""
    if options_json is None:
        return
    value = options_json.get("options") if isinstance(options_json, dict) else options_json
    if not isinstance(value, list):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目选项结构无效")
    if all(isinstance(item, str) for item in value):
        return  # 真正的旧字符串数组兼容，不凭位置生成关联身份。
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "题目选项结构无效")
        label = item.get("label", item.get("key"))
        if not isinstance(label, str) or label not in OPTION_LABELS or label in seen:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "选项标签必须为唯一的 A—H，请核对缺失或重复标签")
        if not isinstance(item.get("text"), str):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "选项文本类型无效")
        seen.add(label)


def bound_option_labels(figures: object) -> set[str]:
    """当前题干配图上的显式标签；资产存在性/题内来源由写入与发布校验。"""
    if not isinstance(figures, list):
        return set()
    return {figure["option_label"] for figure in figures if isinstance(figure, dict)
            and not figure.get("duplicate_of") and figure.get("role") == "stem" and isinstance(figure.get("option_label"), str)
            and figure["option_label"] in OPTION_LABELS}


def unbound_option_labels(options_json: object, figures: object) -> list[str]:
    entries = structured_option_entries(options_json) or []
    bound = bound_option_labels(figures)
    return [entry["label"] or "未设标签" for entry in entries
            if not entry["text"].strip() and entry["label"] not in bound]


def assert_option_labels_referenced(options_json: object, figures: object) -> None:
    assert_option_identity(options_json)
    entries = structured_option_entries(options_json) or []
    labels = {entry["label"] for entry in entries if entry["label"]}
    for figure in figures if isinstance(figures, list) else []:
        if isinstance(figure, dict) and figure.get("option_label") is not None and figure["option_label"] not in labels:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "选项配图引用了不存在的选项标签")


def require_option_figure_binding(options_json: object, figures: object) -> None:
    """发布门禁：有效唯一身份、有效题干图关联以及实际存在的标签。"""
    assert_option_labels_referenced(options_json, figures)
    missing = unbound_option_labels(options_json, figures)
    if missing:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "纯图片选项缺少有效配图关联：" + "、".join(sorted(missing)))
