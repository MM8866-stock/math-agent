"""Detect an exact options-only Markdown table without rewriting the question body."""

from __future__ import annotations

import re

from app.services.imports.english_recognition import validate_english_extract_fields
from app.services.imports.physics_recognition import physics_option_scope_error


def english_option_scope_error(raw: object) -> str | None:
    """校验英语逐题识别的题型与选项作用域契约，阻断题组选项拆入顶层或共享词库 A—K 在 H 处截断。"""
    try:
        validate_english_extract_fields(raw)
    except ValueError as exc:
        return str(exc)
    return None


__all__ = ["english_option_scope_error", "has_duplicate_option_table", "physics_option_scope_error"]


def has_duplicate_option_table(raw: object) -> bool:
    """Only flag a whole table matching all labelled options, not arbitrary data tables.

    Ambiguous content is never deleted. The caller asks the recognizer to correct
    its output once, and rejects an unchanged duplicate rather than publishing it.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("stem_markdown"), str):
        return False
    options = raw.get("options")
    if not isinstance(options, list) or not 2 <= len(options) <= 8:
        return False
    if any(not isinstance(item, dict) or not isinstance(item.get("text"), str)
           or item.get("label") != chr(65 + index) for index, item in enumerate(options)):
        return False
    texts = [_compact(item["text"]) for item in options]
    if not all(texts):
        return False
    labels = [item["label"] for item in options]
    # Ignore code fences: a fenced table can be intentional quoted source code.
    in_fence = False
    rows: list[list[str]] = []
    for line in [*raw["stem_markdown"].splitlines(), ""]:
        if line.lstrip().startswith(("```", "~~~")):
            in_fence = not in_fence
        if not in_fence and line.strip().startswith("|") and line.strip().endswith("|"):
            rows.append([cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip()[1:-1])])
            continue
        if _matches(rows, labels, texts):
            return True
        rows = []
    return False


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _matches(rows: list[list[str]], labels: list[str], texts: list[str]) -> bool:
    if len(rows) < 2 or not all(re.fullmatch(r":?-{3,}:?", cell) for cell in rows[1]):
        return False
    content = [rows[0], *rows[2:]]
    # Horizontal A/B/C/D header plus one row of values.
    if len(content) == 2 and content[0] == labels and list(map(_compact, content[1])) == texts:
        return True
    cells = [cell for row in content for cell in row if cell.strip()]
    # Each cell includes its own A. / B. label. No headers or extra data allowed.
    matches = [re.fullmatch(r"([A-H])\s*[.．、:：)）]\s*(.+)", cell) for cell in cells]
    return len(matches) == len(labels) and all(
        match is not None and match[1] == label and _compact(match[2]) == text
        for match, label, text in zip(matches, labels, texts)
    )
