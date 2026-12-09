"""选项序号只显示一次。疑似序号只用于核对，不能凭字符串形状删除正文。"""
from __future__ import annotations

import re


OPTION_MARKER_PATTERN = r"(?:([A-H])[.．、:：)）]|[（(]([A-H])[)）])"
_LEADING_MARKER = re.compile(r"\s*" + OPTION_MARKER_PATTERN)
PREFIX_PROBLEM = "option_prefix_unresolved"


def leading_markers(text: str) -> str:
    """返回正文开头的显式序号字母序列；裸字母、公式和续行不算序号。"""
    first_line = text.lstrip().partition("\n")[0]
    markers = []
    pos = 0
    while match := _LEADING_MARKER.match(first_line, pos):
        markers.append(match[1] or match[2])
        pos = match.end()
    return "".join(markers)


def source_body_markers(bundle: dict, *, student: bool) -> dict[str, str]:
    """已独立标出原卷序号后，正文仍以标号形态开头的特例，如 A. A. Einstein。"""
    excluded = {p["part_id"] for p in bundle.get("parts") or []
                if student and p.get("role") in {"answer", "solution"}}
    consumed, started = set(), set()
    proven = {}
    for row in bundle.get("block_roles") or []:
        if row.get("part_id") in excluded or "graphic_field" in row or row.get("owner_type") != "question":
            continue
        for segment in row.get("text_segments") or []:
            if segment["field"] != "option":
                continue
            label = segment["option_label"]
            if label in started:
                continue
            source = segment["source_text"]
            prefix = segment.get("source_prefix", "")
            if prefix:
                # 封存的 source_prefix 已通过精确开头与 option_label 双重校验。
                consumed.add(label)
            body = source[len(prefix):].strip()
            if body:
                started.add(label)
                if label in consumed and (markers := leading_markers(body)):
                    proven[label] = markers
    return proven


def _display_rows(options):
    """与题目预览一致；旧字符串的位次仅供显示，禁止回写成选项身份。"""
    items = options.get("options", options) if isinstance(options, dict) else options
    if isinstance(items, dict):
        for label, body in items.items():
            if isinstance(body, (str, int, float)) and not isinstance(body, bool):
                yield label, str(body)
    elif isinstance(items, list):
        for index, item in enumerate(items):
            if isinstance(item, str):
                yield chr(ord("A") + index), item
            elif isinstance(item, dict) and isinstance(item.get("text"), str):
                label = item.get("label")
                yield label if isinstance(label, str) and label else chr(ord("A") + index), item["text"]


def prefix_conflicts(options, proven: dict[str, str]) -> list[str]:
    observed = {label: leading_markers(body) for label, body in _display_rows(options)}
    return sorted(label for label in observed.keys() | proven.keys()
                  if observed.get(label, "") != proven.get(label, ""))


def review_prefix_conflicts(options, bundle: dict) -> list[str]:
    # 新请求冻结正文开头证据；旧版已保存的审核凭证按原契约重放。
    if "option_body_markers" not in bundle:
        return []
    return prefix_conflicts(options, bundle["option_body_markers"])


def prefix_repair_conflicts(before, after, bundle: dict) -> list[str]:
    if "option_body_markers" not in bundle:
        return []
    conflicts = set(review_prefix_conflicts(after, bundle))
    # 当显式序号和残留序号都指向 A 时，删掉整个 A 项不能算作修复重复。
    retained = {label for label, _ in _display_rows(after)}
    for label, body in _display_rows(before):
        if label not in retained and leading_markers(body) == label:
            conflicts.add(label)
    return sorted(conflicts)


def option_display_preview(options) -> list[str]:
    """只补充易混淆的行首供对照；完整文字仍由原始字段提供。"""
    return [f"[{label}] {body[:80]}{'…' if len(body) > 80 else ''}"
            for label, body in _display_rows(options) if leading_markers(body)]


REVIEW_PREFIX_INSTRUCTION = "预览[标签]与正文分开。原图 A. 3/10 显示为 [A] A. 3/10 属转录错误；保留正文 A∩B、A. Einstein。字母错位须核对整组。"
