"""纯图片选项与配图关联的共享判定。

选项保留 {label,text} 结构；空文本选项必须有有效图引用才完整。
标签不按数组位置或图片数量推断，普通题干图不自动标注 ABCD。
"""

from __future__ import annotations

from app.utils.errors import BusinessError, ErrorCode

OPTION_LABELS = frozenset("ABCDEFGH")


def structured_option_entries(options_json: object) -> list[dict] | None:
    """读取结构化 {label,text} 选项条目；非结构化（旧字符串数组）返回 None。"""
    value = options_json
    if isinstance(value, dict):
        value = value.get("options")
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, dict) for item in value)
    ):
        return None
    entries: list[dict] = []
    for item in value:
        label = item.get("label")
        text = item.get("text")
        entries.append(
            {
                "label": label if isinstance(label, str) else None,
                "text": text if isinstance(text, str) else "",
            }
        )
    return entries


def bound_option_labels(figures: object) -> set[str]:
    """题干配图上已显式绑定的选项标签。"""
    labels: set[str] = set()
    if not isinstance(figures, list):
        return labels
    for figure in figures:
        if not isinstance(figure, dict):
            continue
        label = figure.get("option_label")
        if (
            figure.get("role") == "stem"
            and isinstance(label, str)
            and label in OPTION_LABELS
        ):
            labels.add(label)
    return labels


def unbound_option_labels(options_json: object, figures: object) -> list[str]:
    """空文本且缺少有效图绑定的结构化选项标签（待人工核对）。"""
    entries = structured_option_entries(options_json)
    if not entries:
        return []
    bound = bound_option_labels(figures)
    return [
        entry["label"]
        for entry in entries
        if entry["label"] and not entry["text"].strip() and entry["label"] not in bound
    ]


def assert_option_labels_referenced(options_json: object, figures: object) -> None:
    """配图的 option_label 必须指向实际存在的选项标签，否则拒绝写入。"""
    entries = structured_option_entries(options_json) or []
    labels = {entry["label"] for entry in entries if entry["label"]}
    if not isinstance(figures, list):
        return
    for figure in figures:
        if not isinstance(figure, dict):
            continue
        label = figure.get("option_label")
        if label is not None and label not in labels:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "选项配图引用了不存在的选项标签",
            )


def require_option_figure_binding(options_json: object, figures: object) -> None:
    """发布门禁：空文本选项必须绑定有效配图，配图标签必须实际存在。"""
    assert_option_labels_referenced(options_json, figures)
    missing = unbound_option_labels(options_json, figures)
    if missing:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "纯图片选项缺少有效配图关联："
            + "、".join(sorted(missing)),
        )
