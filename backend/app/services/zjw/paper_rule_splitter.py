"""ZJW 试卷 Markdown 的确定性规则切题。"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import hashlib
import re
from typing import Iterable, Protocol
import uuid

from app.services.questions.normalization import answer_section_start


RULE_VERSION = "zjw-paper-rules-v1"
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
_MARKER_BEGIN_RE = re.compile(r"(?mi)^[^\S\n]*(?:#{1,6}[^\S\n]*)?MA_Q_BEGIN\b[^\n]*$")
_MARKER_END_RE = re.compile(r"(?mi)^[^\S\n]*(?:#{1,6}[^\S\n]*)?MA_Q_END\b[^\n]*$")
_MARKER_LINE_RE = re.compile(r"(?i)^[^\S\n]*(?:#{1,6}[^\S\n]*)?MA_Q_(?:BEGIN|END)\b")
_MARKER_KV_RE = re.compile(r"\b(order|no|external|paper|type)=([^\s]+)")
_MARKER_TITLE_RE = re.compile(r"^[^\S\n]*(?:#{1,6}[^\S\n]*)?【题目标记】")
class ZjwSourceQuestionLike(Protocol):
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
        return hashlib.sha256(self.stem_markdown.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ZjwRuleSplitResult:
    """一次纯试卷规则切题的纯策略结果。"""

    matches: list[ZjwRuleSplitMatch]
    unmatched_source_question_ids: list[uuid.UUID]
    report: dict

    @property
    def status(self) -> str:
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
    """优先按 ZJW PDF marker 切分；无 marker 时回退行首题号规则。"""

    marker_chunks = _split_marker_candidates(full_markdown)
    if marker_chunks:
        return marker_chunks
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
    if not anchors:
        stripped = question_region.strip()
        if not stripped:
            return []
        start = question_region.index(stripped)
        return [StableSplitChunk(None, stripped, {"start": start, "end": start + len(stripped)})]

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
        content = full_markdown[start:end].strip()
        question_no = _marker_question_no(anchor)
        chunks.append(StableSplitChunk(question_no, content, {"start": start, "end": end}))
        if split_tail is not None:
            trailing_start = start + split_tail
            trailing = full_markdown[trailing_start:question_region_end].strip()
            actual_start = full_markdown.index(trailing, trailing_start)
            chunks.append(
                StableSplitChunk(
                    None,
                    trailing,
                    {"start": actual_start, "end": actual_start + len(trailing)},
                )
            )
    return chunks


def _split_marker_candidates(full_markdown: str) -> list[StableSplitChunk]:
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
        content = _clean_marker_content(full_markdown[begin.end() : content_end])
        if not content:
            continue
        span_end = end_marker.end() if end_marker else content_end
        chunks.append(
            StableSplitChunk(
                question_no=_marker_question_no_value(values.get("no")),
                content_markdown=content,
                markdown_span={"start": begin.start(), "end": span_end},
                metadata={
                    "source": "zjw_question_marker",
                    "marker": values,
                    "marker_span": {"start": begin.start(), "end": span_end},
                    "content_span": {"start": begin.end(), "end": content_end},
                },
            )
        )
    return chunks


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
    return {key: value for key, value in _MARKER_KV_RE.findall(line)}


def _marker_question_no_value(value: str | None) -> str | None:
    if not value or value.lower() in {"none", "null", "na", "n/a"}:
        return None
    return value if len(value) <= _MAX_CANDIDATE_QUESTION_NO_LENGTH else None


def _clean_marker_content(markdown: str) -> str:
    lines: list[str] = []
    previous_blank = False
    for line in markdown.splitlines():
        stripped = line.strip()
        plain = stripped.strip("*_` ")
        if _MARKER_LINE_RE.match(plain) or _MARKER_TITLE_RE.match(plain):
            continue
        if not stripped:
            if lines and not previous_blank:
                lines.append("")
            previous_blank = True
            continue
        lines.append(line)
        previous_blank = False
    return "\n".join(lines).strip()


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
    if not text or re.match(r"^[A-HＡ-Ｈ]\s*[.．、:)）]", text) or text.startswith(("$", "\\[", "![]")):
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
