"""把审核页上的题干、选项和来源对照还原成可读文本。

切题结果里常混进 OCR 包装：```txt 围栏、【题目标记】、MinerU 空 div，
以及把公式里的「C:」误当成选项。这里只生成展示和人工修订用的文本，
不改动已经入库的原始切题证据。
"""

from __future__ import annotations

import re
from typing import Any

from app.services.questions.normalization import strip_original_question_no


_FENCE_LINE_RE = re.compile(r"^[ \t]*```[A-Za-z0-9]*[ \t]*$")
_MARKER_TITLE_RE = re.compile(r"^[ \t]*(?:#{1,6}[ \t]*)?【题目标记】")
_MARKER_LINE_RE = re.compile(
    r"(?i)^[ \t]*(?:#{1,6}[ \t]*)?"
    r"(?:MAQBEGIN|MAQEND|MA(?:\\)?[_\t ]+(?:Q|0)(?:\\)?[_\t ]+(?:BEGIN|END))\b"
)
_MINERU_DIV_RE = re.compile(r"</?div\b[^>]*>", re.IGNORECASE)
_TABLE_BLOCK_RE = re.compile(r"<table\b[^>]*>[\s\S]*?</table\s*>", re.IGNORECASE)
_QUESTION_LINE_RE = re.compile(r"(?m)^[ \t]*\d{1,3}[ \t]*[.．、)）]")
_MATH_RE = re.compile(
    r"\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$[^$\n]+?\$",
    re.DOTALL,
)
_OPTION_RE = re.compile(r"(?<![A-Za-z0-9])([A-H])[ \t]*[.．、)）][ \t]*")
_OPTION_LABELS = tuple("ABCDEFGH")


def _unescape_plain_underscores(value: str) -> str:
    """把正文里 Markdown 转义的填空线还原成下划线，数学段原样保留。

    公式里的 ``\\_`` 是 KaTeX 渲染字面下划线的写法；连它一起反转义会让连续下划线
    变成非法下标（KaTeX 报 "Expected group after '_'"），整段公式只能退回源码显示。
    """

    parts: list[str] = []
    cursor = 0
    for match in _MATH_RE.finditer(value):
        parts.append(value[cursor : match.start()].replace("\\_", "_"))
        parts.append(match.group(0))
        cursor = match.end()
    parts.append(value[cursor:].replace("\\_", "_"))
    return "".join(parts)


def clean_review_markdown(value: str | None) -> str:
    """去掉题块包装；公式段原样保留（含空格和反斜杠），只在正文还原 Markdown 转义。"""

    if not value:
        return ""
    normalized = value.replace("\r\n", "\n").replace("\r", "\n")
    # 逐行做反转义会漏掉跨行 $$...$$，所以整段先按数学段切分。
    normalized = _unescape_plain_underscores(normalized)
    kept: list[str] = []
    previous_blank = False
    for raw_line in normalized.split("\n"):
        if _MARKER_TITLE_RE.match(raw_line) or _MARKER_LINE_RE.match(raw_line):
            continue
        if _FENCE_LINE_RE.match(raw_line):
            continue
        line = _MINERU_DIV_RE.sub("", raw_line).rstrip()
        if not line.strip():
            if kept and not previous_blank:
                kept.append("")
            previous_blank = True
            continue
        kept.append(line)
        previous_blank = False
    return "\n".join(kept).strip()


def present_review_content(
    markdown: str | None,
    *,
    stem_text: str | None = None,
    options_json: Any = None,
    question_type: str | None = None,
    question_no: str | None = None,
    figures: Any = None,
) -> dict[str, Any]:
    """由切题原文恢复题干和选项；原文不可用时再整理已存字段。

    结构化 {label,text} 选项始终给出 additive 的 option_entries；纯图片选项
    （空 text）依赖题干配图上的 option_label 绑定，未绑定的标签明确待核对，
    不按数组位置或图片数量重新生成标签。
    """

    from app.services.questions.option_figures import (
        bound_option_labels,
        structured_option_entries,
    )

    source = clean_review_markdown(markdown)
    stored_stem = clean_review_markdown(stem_text)
    stored_options = clean_option_list(options_json)
    stem, options = _split_stem_and_options(source) if source else ("", [])
    if not _options_usable(options):
        options = stored_options if _options_usable(stored_options) else []
    if not stem:
        stem = stored_stem
    stem = strip_original_question_no(stem, question_no)
    resolved_type = question_type or "unknown"
    entries = structured_option_entries(options_json)
    if entries is not None:
        # 来源拆出的文字按明确 A/B/... 身份对齐，绝不按存储数组位置重标。
        recovered = dict(zip(_OPTION_LABELS, options)) if source and _options_usable(_split_stem_and_options(source)[1]) else {}
        entries = [{"label": entry["label"], "text": recovered.get(entry["label"], clean_review_markdown(entry["text"]))} for entry in entries]
    if entries is not None:
        # 待核对：空文本（或清洗后为空）且未绑定有效题干配图的选项标签。
        bound = bound_option_labels(figures)
        pending = [
            entry["label"]
            for entry in entries
            if entry["label"]
            and not clean_review_markdown(entry["text"]).strip()
            and entry["label"] not in bound
        ]
        has_options = len(entries) >= 2 and not pending
        if has_options and resolved_type in {"unknown", "choice"}:
            resolved_type = "choice"
        elif pending and resolved_type == "choice":
            resolved_type = "unknown"
    else:
        pending = []
        if len(options) >= 2 and resolved_type in {"unknown", "choice"}:
            resolved_type = "choice"
        elif resolved_type == "choice" and not options:
            resolved_type = "unknown"
    return {
        "markdown": source,
        "stem_text": stem,
        "options": options,
        "option_entries": entries or [],
        "option_entries_pending": pending,
        "question_type": resolved_type,
    }


def _split_stem_and_options(text: str) -> tuple[str, list[str]]:
    masked = _MATH_RE.sub(lambda match: " " * len(match.group(0)), text)
    # 非空白占位避免选项标记末尾的空白匹配吞掉紧随其后的表格标签。
    masked = _TABLE_BLOCK_RE.sub(lambda match: re.sub(r"[^\n]", "#", match.group(0)), masked)
    matches = [
        match
        for match in _OPTION_RE.finditer(masked)
        if _line_start(masked, match.start())
    ]
    start_index = next((index for index, match in enumerate(matches) if match.group(1) == "A"), None)
    if start_index is None:
        return text.strip(), []
    run = [matches[start_index]]
    expected = 1
    for match in matches[start_index + 1 :]:
        label = match.group(1)
        if expected >= len(_OPTION_LABELS) or label != _OPTION_LABELS[expected]:
            break
        run.append(match)
        expected += 1
    if len(run) < 2:
        return text.strip(), []
    options: list[str] = []
    for index, match in enumerate(run):
        end = run[index + 1].start() if index + 1 < len(run) else len(text)
        option = _cut_following_question(text[match.end() : end])
        if not option:
            return text.strip(), []
        options.append(option)
    return text[: run[0].start()].strip(), options


def _line_start(text: str, index: int) -> bool:
    line_start = text.rfind("\n", 0, index) + 1
    return not text[line_start:index].strip()


def _cut_following_question(fragment: str) -> str:
    masked = _TABLE_BLOCK_RE.sub(lambda match: re.sub(r"[^\n]", " ", match.group(0)), fragment)
    match = _QUESTION_LINE_RE.search(masked)
    if match and match.start() > 0:
        fragment = fragment[: match.start()]
    return fragment.strip()


def clean_option_list(value: Any) -> list[str]:
    """清洗选项列表文本，任一项非法时返回空列表。"""
    if isinstance(value, dict):
        value = value.get("options")
    if not isinstance(value, list):
        return []
    cleaned: list[str] = []
    for item in value:
        if isinstance(item, str):
            option_text = item
        elif isinstance(item, dict):
            option_text = item.get("text")
        else:
            return []
        if not isinstance(option_text, str):
            return []
        text = clean_review_markdown(option_text)
        if not text:
            return []
        cleaned.append(text)
    return cleaned


def _options_usable(options: list[str]) -> bool:
    if len(options) < 2:
        return False
    for option in options:
        if len(option) > 280 or "```" in option or "mineru-algorithm" in option:
            return False
        if option.count("$") % 2 == 1:
            return False
    return True
