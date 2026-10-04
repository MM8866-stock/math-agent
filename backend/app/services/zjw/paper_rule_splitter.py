"""ZJW 试卷 Markdown 的确定性规则切题。"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import re
from typing import Iterable, Protocol
import uuid

from app.services.questions.normalization import answer_section_start


RULE_VERSION = "zjw-paper-rules-v2"
_MAX_CANDIDATE_QUESTION_NO_LENGTH = 64
_QUESTION_NO_TOKEN = r"(?:\d+|[一二三四五六七八九十百]+|[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ]+|[IVXLCDM]+)"
_SECTION_HEADING_RE = re.compile(
    r"^(?:单项|多项|不定项)?选择题|填空题|解答题|证明题|判断题|计算题|综合题"
)
_SECTION_BOUNDARY_RE = re.compile(
    r"(?m)^[^\S\n]*(?:#{1,6}[^\S\n]*)?"
    r"(?:[一二三四五六七八九十]+[^\S\n]*[、.．][^\S\n]*)?"
    r"(?:单项|多项|不定项)?(?:选择题|填空题|解答题|证明题|判断题|计算题|综合题)"
    r"[^\S\n]*$"
)
_MARKER_SEPARATOR = r"(?:\\)?[_ \t]+"
_LEGACY_MARKER_PREFIX = rf"MA{_MARKER_SEPARATOR}(?:Q|0){_MARKER_SEPARATOR}"
_MARKER_BEGIN_TOKEN = rf"(?:MAQBEGIN|{_LEGACY_MARKER_PREFIX}BEGIN)"
_MARKER_END_TOKEN = rf"(?:MAQEND|{_LEGACY_MARKER_PREFIX}END)"
_MARKER_BEGIN_RE = re.compile(
    rf"(?mi)^[^\S\n]*(?:#{{1,6}}[^\S\n]*)?{_MARKER_BEGIN_TOKEN}\b[^\n]*$"
)
_MARKER_END_RE = re.compile(
    rf"(?mi)^[^\S\n]*(?:#{{1,6}}[^\S\n]*)?{_MARKER_END_TOKEN}\b[^\n]*$"
)
_MARKER_LINE_RE = re.compile(
    rf"(?i)^[^\S\n]*(?:#{{1,6}}[^\S\n]*)?(?:{_MARKER_BEGIN_TOKEN}|{_MARKER_END_TOKEN})\b"
)
_MARKER_KV_RE = re.compile(r"\b(order|no|external|paper|type)=([^\s]+)")
_MARKER_TITLE_RE = re.compile(r"^[^\S\n]*(?:#{1,6}[^\S\n]*)?【题目标记】")
_LEGACY_MARKER_TOKEN_RE = re.compile(
    rf"(?i){_LEGACY_MARKER_PREFIX}(?:BEGIN|END)\b[^\n]*"
)
_LEGACY_MARKER_DOCUMENT_RE = re.compile(
    rf"(?i){_LEGACY_MARKER_PREFIX}(?:BEGIN|END)\b"
)
_LEGACY_TEXT_FENCE_RE = re.compile(
    r"^[^\S\n]*```(?:txt)?[^\S\n]*$", re.IGNORECASE
)
_LEGACY_TEXT_FENCE_CLOSE_RE = re.compile(r"^[^\S\n]*```[^\S\n]*$")
# OCR 常把 wrapper 的围栏读成带语言名或不配对的单边行；按 marker 切块时它们会落到
# 块首/块尾变成题干噪声，需要单独清理。
_ANY_FENCE_ONLY_RE = re.compile(r"^[^\S\n]*```[A-Za-z0-9]*[^\S\n]*$")
_FENCED_MARKER_RE = re.compile(
    rf"(?m)^[^\S\n]*```[^\n]*\n[^\S\n]*(?:#{{1,6}}[^\S\n]*)?"
    rf"(?:{_MARKER_BEGIN_TOKEN}|{_MARKER_END_TOKEN})\b"
)


class ZjwSourceQuestionLike(Protocol):
    """规则切题所需的来源题字段视图。"""
    id: uuid.UUID
    source_order: int
    question_no: str | None
    question_no_norm: int | None
    section_title: str | None
    question_type_norm: str | None
    answer_html_path: str | None
    solution_html_path: str | None
    status: str
    error_code: str | None
    error_message: str | None


class OcrBlockLike(Protocol):
    """规则切题所需的 OCR 块字段视图。"""
    id: uuid.UUID
    page_no: int
    markdown_text: str | None
    text: str | None


@dataclass(frozen=True)
class StableSplitChunk:
    """一个可持久化的 Markdown 切题区间。"""

    question_no: str | None
    content_markdown: str
    markdown_span: dict[str, int]
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ZjwRuleSplitMatch:
    """一条来源题与 Markdown 区间的纯策略匹配结果。"""

    source_question: ZjwSourceQuestionLike
    stem_markdown: str
    markdown_span: dict[str, int]
    page_range: list[int]
    block_ids: list[str]
    confidence: Decimal
    evidence: dict
    warnings: list[str] = field(default_factory=list)

    @property
    def markdown_hash(self) -> str:
        """返回题干 Markdown 的 SHA-256，用于比对切题结果。"""
        return hashlib.sha256(self.stem_markdown.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ZjwRuleSplitResult:
    """一次纯试卷规则切题的纯策略结果。"""

    matches: list[ZjwRuleSplitMatch]
    unmatched_source_question_ids: list[uuid.UUID]
    report: dict

    @property
    def status(self) -> str:
        """按匹配与未匹配数量得出结果状态：失败、部分成功或成功。"""
        if not self.matches:
            return "failed"
        if self.unmatched_source_question_ids:
            return "partial"
        return "succeeded"


def split_pure_paper_questions(
    *,
    source_questions: Iterable[ZjwSourceQuestionLike],
    full_markdown: str,
    ocr_blocks: Iterable[OcrBlockLike] = (),
) -> ZjwRuleSplitResult:
    """按来源题顺序和题号锚点切分纯试卷，不依赖 ORM 持久化。"""

    ordered_questions = sorted(source_questions, key=lambda question: question.source_order)
    anchors = _find_question_anchors(full_markdown, ordered_questions)
    blocks = list(ocr_blocks)
    matches: list[ZjwRuleSplitMatch] = []
    unmatched: list[uuid.UUID] = []

    for index, question in enumerate(ordered_questions):
        start = anchors.get(question.id)
        if start is None:
            question.status = "failed"
            question.error_code = "ZJW_SPLIT_LOW_CONFIDENCE"
            question.error_message = "未在整卷 Markdown 中匹配到题号 anchor"
            unmatched.append(question.id)
            continue
        next_start = _next_anchor_position(anchors, ordered_questions[index + 1 :])
        end = next_start if next_start is not None else len(full_markdown)
        stem_markdown = full_markdown[start:end].strip()
        page_range, block_ids = _locate_blocks(question, blocks)
        confidence = _confidence_for(question, stem_markdown, page_range)
        warnings = [] if confidence >= Decimal("0.80") else ["low_confidence"]
        matches.append(
            ZjwRuleSplitMatch(
                source_question=question,
                stem_markdown=stem_markdown,
                markdown_span={"start": start, "end": end},
                page_range=page_range,
                block_ids=block_ids,
                confidence=confidence,
                evidence={
                    "rule_version": RULE_VERSION,
                    "anchor": question.question_no,
                    "source_order": question.source_order,
                    "section_title": question.section_title,
                    "question_type": question.question_type_norm,
                    "answer_html_available": bool(question.answer_html_path),
                    "solution_html_available": bool(question.solution_html_path),
                },
                warnings=warnings,
            )
        )

    return ZjwRuleSplitResult(
        matches=matches,
        unmatched_source_question_ids=unmatched,
        report={
            "rule_version": RULE_VERSION,
            "expected": len(ordered_questions),
            "matched": len(matches),
            "unmatched": len(unmatched),
            "strategy": "rule",
        },
    )


def split_markdown_candidates(full_markdown: str) -> list[StableSplitChunk]:
    """优先采用完整可信的 ZJW marker，否则回退至行首题号规则。

    MinerU 的版面模型只保证 marker 的取值，不保证输出块的顺序，也会丢掉落款
    ``MAQEND`` 行，因此 marker 路径改为「按 ``MAQBEGIN`` 切块 + 按 marker 的
    ``order`` 归位」，并要求块内确实带着自己那道题的题号（见
    ``_marker_chunks_are_reliable``）：OCR 丢正文时 marker 往往还在，只有题号能锚住内容。
    """

    legacy_marker_context = bool(_LEGACY_MARKER_DOCUMENT_RE.search(full_markdown))
    # 围栏化的 marker（OCR 把 wrapper 读成 ```txt 块）同样需要历史 wrapper 清理，
    # 否则按 marker 切块时块首/块尾会留下围栏噪声。
    wrapper_context = legacy_marker_context or bool(
        _FENCED_MARKER_RE.search(full_markdown)
    )
    marker_chunks = _split_marker_candidates(
        full_markdown,
        clean_legacy_wrappers=wrapper_context,
    )
    # 历史 ``MA_Q_BEGIN`` 数据仍走行首题号路径：它的清理与边界规则是为该路径设计的，
    # 且旧数据一律要求重新渲染/重切，不在这里改用顺序无关的 marker 归位。
    if not legacy_marker_context and _marker_chunks_are_reliable(marker_chunks):
        return _order_marker_chunks(marker_chunks)
    line_chunks = _split_line_anchor_candidates(
        full_markdown,
        clean_legacy_wrappers=wrapper_context,
    )
    if _MARKER_BEGIN_RE.search(full_markdown):
        return _mark_marker_fallback(line_chunks)
    return line_chunks


def _order_marker_chunks(chunks: list[StableSplitChunk]) -> list[StableSplitChunk]:
    """按 marker 的 ``order`` 归位：OCR 输出顺序不可信，marker 值才可信。"""

    return sorted(chunks, key=lambda chunk: int(chunk.metadata["marker"]["order"]))


def _mark_marker_fallback(chunks: list[StableSplitChunk]) -> list[StableSplitChunk]:
    """保留 marker 异常事实，供上游在有预期清单时 fail-closed。"""

    return [
        StableSplitChunk(
            question_no=chunk.question_no,
            content_markdown=chunk.content_markdown,
            markdown_span=chunk.markdown_span,
            metadata={
                **chunk.metadata,
                "source": "zjw_marker_fallback",
                "marker_validation": "failed",
            },
        )
        for chunk in chunks
    ]


def _split_line_anchor_candidates(
    full_markdown: str,
    *,
    clean_legacy_wrappers: bool = False,
) -> list[StableSplitChunk]:
    answer_start = answer_section_start(full_markdown)
    question_region_end = answer_start if answer_start is not None else len(full_markdown)
    question_region = full_markdown[:question_region_end]
    # 不能把任意行首正文当作题号；只接受常规数字/罗马数字题号，或教材中的例题标签。
    anchor_pattern = re.compile(
        rf"(?m)^[^\S\n]*(?![A-HＡ-Ｈ][^\S\n]*[.．、:)）])(?!!\[)(?:"
        r"【题号】[^\S\n]*([^\s]+)|"
        r"(【(?:例|变式|习题|练习)[^】\]]*】)|"
        rf"[（(][^\S\n]*({_QUESTION_NO_TOKEN})[^\S\n]*[）)]|"
        rf"(?:第[^\S\n]*)?({_QUESTION_NO_TOKEN})[^\S\n]*[.．、)）]"
        r")[^\S\n]*"
    )
    markers = list(anchor_pattern.finditer(question_region))
    anchors = [
        marker
        for marker in markers
        if _is_persistable_question_anchor(marker)
        and not _is_section_heading(question_region, marker)
    ]
    # 已有标准题号时，行首 (1)/(2) 是同一道大题的小问而不是新题。
    standard_anchors = [
        marker for marker in anchors if not marker.group(0).lstrip().startswith(("(", "（"))
    ]
    if standard_anchors:
        anchors = standard_anchors
    if not anchors:
        stripped = _clean_marker_content(
            question_region,
            clean_legacy_wrappers=clean_legacy_wrappers,
        )
        if not stripped:
            return []
        start = question_region.index(question_region.strip())
        return [StableSplitChunk(None, stripped, {"start": start, "end": question_region_end})]

    section_boundaries = [match.start() for match in _SECTION_BOUNDARY_RE.finditer(question_region)]
    chunks: list[StableSplitChunk] = []
    for index, anchor in enumerate(anchors):
        start = anchor.start()
        end = _next_boundary_start(
            anchor,
            anchors=anchors,
            section_boundaries=section_boundaries,
            fallback=question_region_end,
        )
        split_tail = _trailing_unnumbered_start(full_markdown[start:end]) if index == len(anchors) - 1 else None
        if split_tail is not None:
            end = start + split_tail
        content = _clean_marker_content(
            full_markdown[start:end],
            clean_legacy_wrappers=clean_legacy_wrappers,
        )
        question_no = _marker_question_no(anchor)
        if content:
            chunks.append(StableSplitChunk(question_no, content, {"start": start, "end": end}))
        if split_tail is not None:
            trailing_start = start + split_tail
            trailing_raw = full_markdown[trailing_start:question_region_end].strip()
            if not trailing_raw:
                continue
            actual_start = full_markdown.index(trailing_raw, trailing_start)
            trailing = _clean_marker_content(
                trailing_raw,
                clean_legacy_wrappers=clean_legacy_wrappers,
            )
            if trailing:
                chunks.append(
                    StableSplitChunk(
                        None,
                        trailing,
                        {"start": actual_start, "end": actual_start + len(trailing_raw)},
                    )
                )
    return chunks


def _split_marker_candidates(
    full_markdown: str,
    *,
    clean_legacy_wrappers: bool = False,
) -> list[StableSplitChunk]:
    begins = list(_MARKER_BEGIN_RE.finditer(full_markdown))
    if not begins:
        return []
    chunks: list[StableSplitChunk] = []
    for index, begin in enumerate(begins):
        values = _marker_values(begin.group(0))
        next_begin_start = begins[index + 1].start() if index + 1 < len(begins) else len(full_markdown)
        end_marker = _matching_end_marker(
            full_markdown,
            start=begin.end(),
            end=next_begin_start,
            order=values.get("order"),
        )
        content_end = end_marker.start() if end_marker else next_begin_start
        content_start = begin.end()
        if clean_legacy_wrappers:
            # OCR 把 marker 包在 ```txt 围栏里：本块 marker 之后的闭合围栏、以及下一个
            # marker 之前紧贴的开围栏，都属于 marker 自己的排版包装，不属于题干正文。
            content_start = _skip_following_fence_line(full_markdown, content_start)
            content_end = _skip_preceding_fence_line(full_markdown, content_end)
        content = _clean_marker_content(
            full_markdown[content_start:content_end],
            clean_legacy_wrappers=clean_legacy_wrappers,
        )
        if not content:
            continue
        span_end = end_marker.end() if end_marker else next_begin_start
        chunks.append(
            StableSplitChunk(
                question_no=_marker_question_no_value(values.get("no")),
                content_markdown=content,
                markdown_span={"start": begin.start(), "end": span_end},
                metadata={
                    "source": "zjw_question_marker",
                    "marker": values,
                    "has_matching_end": end_marker is not None,
                    "marker_span": {"start": begin.start(), "end": span_end},
                    "content_span": {"start": content_start, "end": content_end},
                },
            )
        )
    return chunks


def _skip_following_fence_line(markdown: str, position: int) -> int:
    """跳过紧跟在 marker 行之后的单边围栏行（含其后的空行）。"""

    cursor = position
    while cursor < len(markdown) and markdown[cursor] in " \t":
        cursor += 1
    if cursor >= len(markdown) or markdown[cursor] != "\n":
        return position
    line_end = markdown.find("\n", cursor + 1)
    line = markdown[cursor + 1 : line_end if line_end != -1 else len(markdown)]
    if not _ANY_FENCE_ONLY_RE.fullmatch(line):
        return position
    return cursor + 1 if line_end == -1 else line_end + 1
def _skip_preceding_fence_line(markdown: str, position: int) -> int:
    """紧贴在本块结束位置之前的那一行若是单边围栏，则排除在正文之外。

    只处理严格相邻的情况：下一个 marker 的包装开围栏紧贴在它自己的 marker 行上方。
    与正文之间隔着空行的围栏属于题干自己的代码块，不能动。
    """

    if position <= 0:
        return position
    line_end = position - 1 if markdown[position - 1] == "\n" else position
    line_start = markdown.rfind("\n", 0, line_end) + 1
    if not _ANY_FENCE_ONLY_RE.fullmatch(markdown[line_start:line_end]):
        return position
    return line_start
    return line_start


_TOP_LEVEL_QUESTION_NO_RE = re.compile(
    r"(?m)^[^\S\n]*(?:第[^\S\n]*)?(\d+)[^\S\n]*[.．、)）]"
)


def top_level_question_numbers(markdown: str) -> list[str]:
    """返回行首标准题号；不把 (1)/(2) 这类大题小问计为独立题。"""

    return [match.group(1) for match in _TOP_LEVEL_QUESTION_NO_RE.finditer(markdown)]


def _marker_chunks_are_reliable(chunks: list[StableSplitChunk]) -> bool:
    """要求每个题块自带完整 marker、order 恰好覆盖 1..N，且内容真的属于该题。

    相比旧实现放宽了「OCR 必须按文档顺序输出 marker、``MAQEND`` 行必须齐全」：MinerU
    的版面模型只保证块的取值，不保证块的顺序，也会丢掉落款行；块的先后改由 marker 的
    ``order`` 决定（见 ``_order_marker_chunks``）。

    同时收紧了对内容的校验：题块必须恰好带一个行首题号，且等于 marker 的 ``no``。
    OCR 丢正文时 marker 往往还在（真实数据里出现过 marker 完整而题干整块消失），
    只看 order 与 marker 值发现不了，只有题号能把内容锚住，否则会发布空题干。
    """

    if not chunks:
        return False
    orders: list[int] = []
    for chunk in chunks:
        marker = chunk.metadata.get("marker")
        if not isinstance(marker, dict):
            return False
        raw_order = marker.get("order")
        if not isinstance(raw_order, str) or not raw_order.isdecimal():
            return False
        orders.append(int(raw_order))
        if not chunk.question_no or not chunk.question_no.isdecimal():
            return False
        question_numbers = top_level_question_numbers(chunk.content_markdown)
        if len(question_numbers) != 1 or int(question_numbers[0]) != int(chunk.question_no):
            return False
    if len(set(orders)) != len(orders):
        return False
    return sorted(orders) == list(range(1, len(orders) + 1))


def _matching_end_marker(
    markdown: str,
    *,
    start: int,
    end: int,
    order: str | None,
) -> re.Match[str] | None:
    for marker in _MARKER_END_RE.finditer(markdown, start, end):
        values = _marker_values(marker.group(0))
        if order is None or values.get("order") == order:
            return marker
    return None

def _marker_values(line: str) -> dict[str, str]:
    # OCR 会把标记值里的下划线转义成 ``\_``（如 ``type=fill\_blank``），
    # 归一化后才能与标准 PDF 产物里记录的预期标记逐值比较。
    return {
        key: value.replace("\\_", "_")
        for key, value in _MARKER_KV_RE.findall(line)
    }


def reorder_markdown_by_marker_order(markdown: str) -> str:
    """按 MAQBEGIN 的 order 重排题块，让 Markdown 恢复题目顺序。

    MinerU 会打乱版面阅读顺序，但标记里的 order 仍然可信。题块从每个
    MAQBEGIN 一直取到下一个 MAQBEGIN，序言留在最前面。没有标记或只有一块时
    原样返回，不按行首题号重切。
    """

    begins = list(_MARKER_BEGIN_RE.finditer(markdown))
    if len(begins) < 2:
        return markdown
    blocks: list[tuple[int, int, str]] = []
    for index, begin in enumerate(begins):
        next_start = begins[index + 1].start() if index + 1 < len(begins) else len(markdown)
        order_text = _marker_values(begin.group(0)).get("order")
        order = int(order_text) if order_text and order_text.isdecimal() else 1_000_000 + index
        blocks.append((order, index, markdown[begin.start() : next_start]))
    blocks.sort(key=lambda item: (item[0], item[1]))
    return markdown[: begins[0].start()] + "".join(block for _, _, block in blocks)

def _marker_question_no_value(value: str | None) -> str | None:
    if not value or value.lower() in {"none", "null", "na", "n/a"}:
        return None
    return value if len(value) <= _MAX_CANDIDATE_QUESTION_NO_LENGTH else None


def _clean_marker_content(
    markdown: str,
    *,
    clean_legacy_wrappers: bool = False,
) -> str:
    prepared_lines: list[str] = []
    inside_fence = False
    for line in markdown.splitlines():
        stripped = line.strip()
        plain = stripped.strip("*_` ")
        if _MARKER_LINE_RE.match(plain) or _MARKER_TITLE_RE.match(plain):
            prepared_lines.append("")
            continue
        if clean_legacy_wrappers and not inside_fence:
            # 只在历史 wrapper 语境下的普通正文行清理标记与转义下划线，
            # 真实代码块内容保持原样，避免改写开发者的代码。
            line = _LEGACY_MARKER_TOKEN_RE.sub("", line).replace("\\_", "_").rstrip()
        if stripped.startswith("```"):
            inside_fence = not inside_fence
        prepared_lines.append(line)
    if clean_legacy_wrappers:
        prepared_lines = _strip_empty_legacy_text_fences(prepared_lines)
        # wrapper 围栏由切块边界排除，这里只补一次转义还原：上一轮按原顺序判断
        # 「是否在围栏内」，会把被单边围栏误判成围栏内的题干行跳过。
        prepared_lines = _unescape_wrapper_lines(prepared_lines)

    lines: list[str] = []
    previous_blank = False
    for line in prepared_lines:
        if not line.strip():
            if lines and not previous_blank:
                lines.append("")
            previous_blank = True
            continue
        lines.append(line)
        previous_blank = False
    return "\n".join(lines).strip()


def _unescape_wrapper_lines(lines: list[str]) -> list[str]:
    """在残留围栏之外还原 OCR 转义的标记残留与下划线。

    只处理 wrapper 语境（ZJW marker 文档）：真正的成对代码围栏内部保持原样。
    """

    result: list[str] = []
    inside_fence = False
    for line in lines:
        if line.strip().startswith("```"):
            inside_fence = not inside_fence
            result.append(line)
            continue
        if not inside_fence:
            line = _LEGACY_MARKER_TOKEN_RE.sub("", line).replace("\\_", "_").rstrip()
        result.append(line)
    return result


def _strip_empty_legacy_text_fences(lines: list[str]) -> list[str]:
    """删除仅包裹已去除 marker/title 的历史 ``txt`` 围栏。"""

    kept: list[str] = []
    index = 0
    while index < len(lines):
        line = lines[index]
        if _LEGACY_TEXT_FENCE_RE.fullmatch(line):
            closing_index = index + 1
            while closing_index < len(lines) and not lines[closing_index].strip():
                closing_index += 1
            if (
                closing_index < len(lines)
                and _LEGACY_TEXT_FENCE_CLOSE_RE.fullmatch(lines[closing_index])
            ):
                index = closing_index + 1
                continue
        kept.append(line)
        index += 1
    return kept


def _is_section_heading(markdown: str, marker: re.Match[str]) -> bool:
    question_no = _marker_question_no(marker)
    if question_no.isascii() and any(character.isdigit() for character in question_no):
        return False
    line_end = markdown.find("\n", marker.end())
    remainder = markdown[marker.end() : line_end if line_end >= 0 else len(markdown)].strip()
    return bool(_SECTION_HEADING_RE.match(remainder))


def _is_persistable_question_anchor(marker: re.Match[str]) -> bool:
    """仅接受可写入候选题题号字段的规则锚点。"""

    return len(_marker_question_no(marker)) <= _MAX_CANDIDATE_QUESTION_NO_LENGTH


def _marker_question_no(marker: re.Match[str]) -> str:
    return next(group for group in marker.groups() if group is not None)


def _next_boundary_start(
    current: re.Match[str],
    *,
    anchors: list[re.Match[str]],
    section_boundaries: list[int],
    fallback: int,
) -> int:
    candidates = [anchor.start() for anchor in anchors if anchor.start() > current.start()]
    candidates.extend(position for position in section_boundaries if position > current.start())
    return min(candidates, default=fallback)


def _trailing_unnumbered_start(chunk: str) -> int | None:
    paragraphs = list(re.finditer(r"(?s)(?:^|\n\s*\n)([^\n].*?)(?=\n\s*\n|\Z)", chunk))
    if len(paragraphs) < 3:
        return None
    last = paragraphs[-1]
    text = last.group(1).strip()
    if (
        not text
        or re.match(r"^[A-HＡ-Ｈ]\s*[.．、:)）]", text)
        or re.match(
            rf"^[（(][^\S\n]*{_QUESTION_NO_TOKEN}[^\S\n]*[）)]",
            text,
        )
        or text.startswith(("$", "\\[", "![]"))
    ):
        return None
    return last.start(1)


def _find_question_anchors(
    full_markdown: str,
    questions: list[ZjwSourceQuestionLike],
) -> dict[uuid.UUID, int]:
    anchors: dict[uuid.UUID, int] = {}
    for question in questions:
        if question.question_no_norm is None:
            continue
        question_no = re.escape(str(question.question_no_norm))
        pattern = re.compile(
            rf"(?m)^[^\S\n]*(?:(?:第[^\S\n]*)?{question_no}[^\S\n]*[\.．、)]|"
            rf"[（(][^\S\n]*{question_no}[^\S\n]*[）)]|"
            rf"【题号】[^\S\n]*{question_no})[^\S\n]*"
        )
        match = pattern.search(full_markdown)
        if match:
            anchors[question.id] = match.start()
    return anchors


def _next_anchor_position(
    anchors: dict[uuid.UUID, int],
    later_questions: list[ZjwSourceQuestionLike],
) -> int | None:
    for question in later_questions:
        if question.id in anchors:
            return anchors[question.id]
    return None


def _locate_blocks(
    question: ZjwSourceQuestionLike,
    blocks: list[OcrBlockLike],
) -> tuple[list[int], list[str]]:
    if not blocks:
        return [], []
    needles = [str(question.question_no_norm or ""), getattr(question, "raw_text", "") or ""]
    matched_blocks: list[OcrBlockLike] = []
    for block in blocks:
        text = block.markdown_text or block.text or ""
        if any(needle and needle in text for needle in needles):
            matched_blocks.append(block)
    page_range = sorted({block.page_no for block in matched_blocks})
    block_ids = [str(block.id) for block in matched_blocks]
    return page_range, block_ids


def _confidence_for(
    question: ZjwSourceQuestionLike,
    stem_markdown: str,
    page_range: list[int],
) -> Decimal:
    score = Decimal("0.72")
    if question.question_no_norm is not None:
        score += Decimal("0.12")
    if question.question_type_norm and question.question_type_norm != "unknown":
        score += Decimal("0.06")
    if page_range:
        score += Decimal("0.06")
    if 8 <= len(stem_markdown) <= 4000:
        score += Decimal("0.04")
    return min(score, Decimal("0.99"))
