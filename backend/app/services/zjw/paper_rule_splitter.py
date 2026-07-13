"""ZJW 试卷 Markdown 的确定性规则切题。"""

from __future__ import annotations

from dataclasses import dataclass
import re


RULE_VERSION = "stable-markdown-rules-v1"
_SECTION_HEADING_RE = re.compile(
    r"^(?:单项|多项|不定项)?选择题|填空题|解答题|证明题|判断题|计算题|综合题"
)


@dataclass(frozen=True)
class StableSplitChunk:
    """一个可持久化的 Markdown 切题区间。"""

    question_no: str | None
    content_markdown: str
    markdown_span: dict[str, int]


def split_markdown_candidates(full_markdown: str) -> list[StableSplitChunk]:
    """按行首题号切分，并保留末尾无题号的独立正文块。"""

    anchor_pattern = re.compile(
        r"(?m)^[^\S\n]*(?![A-HＡ-Ｈ][^\S\n]*[.．、:)）])(?!!\[)(?:"
        r"【题号】[^\S\n]*([^\s]+)|"
        r"[（(][^\S\n]*([^\s)）]+)[^\S\n]*[）)]|"
        r"(?:第[^\S\n]*)?([^\s.．、)）]+)[^\S\n]*[.．、)）]"
        r")[^\S\n]*"
    )
    markers = list(anchor_pattern.finditer(full_markdown))
    anchors = [marker for marker in markers if not _is_section_heading(full_markdown, marker)]
    if not anchors:
        stripped = full_markdown.strip()
        if not stripped:
            return []
        start = full_markdown.index(stripped)
        return [StableSplitChunk(None, stripped, {"start": start, "end": start + len(stripped)})]

    chunks: list[StableSplitChunk] = []
    for index, anchor in enumerate(anchors):
        start = anchor.start()
        end = _next_marker_start(markers, anchor, len(full_markdown))
        split_tail = _trailing_unnumbered_start(full_markdown[start:end]) if index == len(anchors) - 1 else None
        if split_tail is not None:
            end = start + split_tail
        content = full_markdown[start:end].strip()
        question_no = next(group for group in anchor.groups() if group is not None)
        chunks.append(StableSplitChunk(question_no, content, {"start": start, "end": end}))
        if split_tail is not None:
            trailing_start = start + split_tail
            trailing = full_markdown[trailing_start:].strip()
            actual_start = full_markdown.index(trailing, trailing_start)
            chunks.append(
                StableSplitChunk(
                    None,
                    trailing,
                    {"start": actual_start, "end": actual_start + len(trailing)},
                )
            )
    return chunks


def _is_section_heading(markdown: str, marker: re.Match[str]) -> bool:
    question_no = next(group for group in marker.groups() if group is not None)
    if question_no.isascii() and any(character.isdigit() for character in question_no):
        return False
    line_end = markdown.find("\n", marker.end())
    remainder = markdown[marker.end() : line_end if line_end >= 0 else len(markdown)].strip()
    return bool(_SECTION_HEADING_RE.match(remainder))


def _next_marker_start(markers: list[re.Match[str]], current: re.Match[str], fallback: int) -> int:
    for marker in markers:
        if marker.start() > current.start():
            return marker.start()
    return fallback


def _trailing_unnumbered_start(chunk: str) -> int | None:
    paragraphs = list(re.finditer(r"(?s)(?:^|\n\s*\n)([^\n].*?)(?=\n\s*\n|\Z)", chunk))
    if len(paragraphs) < 3:
        return None
    last = paragraphs[-1]
    text = last.group(1).strip()
    if not text or re.match(r"^[A-HＡ-Ｈ]\s*[.．、:)）]", text) or text.startswith(("$", "\\[", "![]")):
        return None
    return last.start(1)
