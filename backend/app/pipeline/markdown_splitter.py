"""MarkdownQuestionSplitter — split full.md into individual question candidates.

Pipeline:
  1. Clean: normalize line endings, punctuation, whitespace
  2. Line-split: break into lines with line numbers
  3. Detect question boundaries: 4 regex patterns + continuity validation
  4. Extract fields: options, answer, solution
  5. Output QuestionCandidate[]
"""

import logging
import re
import uuid
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)


# ============================================================================
# Data class for output
# ============================================================================


@dataclass
class QuestionCandidate:
    """A single question extracted from the markdown."""

    candidate_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    question_no: int | None = None
    raw_markdown: str = ""
    stem_text: str = ""
    options_json: dict[str, str] | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    question_type: str = "unknown"  # choice / fill_blank / subjective / proof / unknown
    source_line_start: int = 0
    source_line_end: int = 0
    source_page_start: int | None = None
    source_page_end: int | None = None


# ============================================================================
# Cleaning layer
# ============================================================================


def clean_markdown(text: str) -> str:
    """Normalize line endings, punctuation, and strip noise blocks."""
    # 规则切题前先去掉明显 OCR 噪声和多余空行，降低题号检测误判率。
    # Normalize line endings
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Remove <details>...</details> blocks (OCR noise)
    text = re.sub(
        r"<details>.*?</details>",
        "",
        text,
        flags=re.DOTALL,
    )
    # Collapse 3+ consecutive blank lines → 2
    text = re.sub(r"\n{3,}", "\n\n", text)
    # Strip trailing whitespace per line
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return text.strip()


# ============================================================================
# Question number detection
# ============================================================================

# 题号检测优先使用“强标记”，减少把选项、答案编号或章节号误切成题目。
_Q_NO_PATTERNS = [
    # Pattern 1: "1." / "1、" / "1)" / "1．" at start of line
    re.compile(r"^(\d{1,3})[.、)．]\s*"),
    # Pattern 2: "1 求..."，仅作为弱标记，后续还会结合上下文校验
    re.compile(r"^(\d{1,3})\s+(?=\S)"),
    # Pattern 3: "第1题" / "第 1 题"
    re.compile(r"^第\s*(\d{1,3})\s*题[.、\s]?\s*"),
    # Pattern 4: "例1" / "例 1" / "例题1"
    re.compile(r"^(?:例|例题)\s*(\d{1,3})[.、\s]?\s*"),
    # Pattern 5: "变式1" / "变式 1" / "变式训练1"
    re.compile(r"^(?:变式|变式训练)\s*(\d{1,3})[.、\s]?\s*"),
]

# False positive filters
_FALSE_POSITIVE_PATTERNS = [
    # Year: "2024年" / "2023 年"
    re.compile(r"^(19|20)\d{2}\s*年"),
    # Section number: "1.1" / "2.3.1"
    re.compile(r"^\d{1,2}\.\d{1,2}"),
    # Page number line (just a number, nothing else or very short)
    re.compile(r"^\d{1,3}\s*$"),
    # Date-like: "2024.6" / "2023.12"
    re.compile(r"^(19|20)\d{2}\.\d{1,2}"),
    # Chapter/table-of-contents number: "第一章" / "一、"
    re.compile(r"^[一二三四五六七八九十]+[、.章]"),
]

# Option detection: "A." / "A、" / "A)" / "A "
_OPTION_PATTERN = re.compile(r"^([A-F])[.、)．\s]\s*(.*)", re.DOTALL)

_STRUCTURED_Q_NO_PATTERN = re.compile(
    r"^(?:第\s*\d{1,3}\s*题|例题?\s*\d{1,3}|变式(?:训练)?\s*\d{1,3})"
)
_NUMBERED_Q_NO_PATTERN = re.compile(r"^\d{1,3}[.、)．]")
_STANDALONE_ANSWER_HEADING = re.compile(r"^(?:参考答案|答案)[:：]?$")
_BOUNDARY_CUE_PATTERN = re.compile(
    r"(求|计算|证明|已知|若|设|如图|下列|选择|填空|解答|判断|化简|方程|函数|向量|概率|面积|周长|题|问题|值|的是|为\s*\(|为（)"
)

# Answer section markers
_ANSWER_MARKERS = [
    "【答案】",
    "答案：",
    "答案:",
    "答案】",
    "参考答案：",
    "参考答案:",
    "【参考答案】",
    "故答案为",
    "答案是",
    "答案选",
]

# Solution section markers
_SOLUTION_MARKERS = [
    "解析：",
    "解析:",
    "解：",
    "详解：",
    "解答：",
    "证明：",
    "【解析】",
    "【解答】",
    "【分析】",
]

_QUESTION_CUE_PATTERN = re.compile(
    r"(已知|求证|证明|求|计算|判断|选择|若|则|如图|下列|其中|"
    r"值为|坐标|取值范围|正确|错误|的是|是\(|是（|填空|设\s*[$A-Za-z\\])"
)

_SECTION_HEADING_PATTERN = re.compile(
    r"^#+\s*(?:"
    r"[一二三四五六七八九十]+[、.．]|"
    r"\d+\s*[.．、]\s*|"
    r"\(\d+\)|"
    r"学习目标|知识总结|经典例题|巩固练习|变式训练|课堂练习|课后练习"
    r")"
)


def _is_false_positive(line: str, num: int) -> bool:
    """Check if a line that matches a number pattern is actually a false positive."""
    # 题号正则会命中年份、章节号、页码等，这里先做第一层业务过滤。
    stripped = line.strip()
    for pat in _FALSE_POSITIVE_PATTERNS:
        if pat.match(stripped):
            return True
    # Filter: very large numbers unlikely to be question numbers
    if num > 500:
        return True
    return False


def _looks_like_global_answer_heading(line: str) -> bool:
    """Return True for document-level answer keys, not per-question answers."""
    stripped = line.strip()
    if _STANDALONE_ANSWER_HEADING.match(stripped):
        return True
    if stripped.startswith(("答案：", "答案:", "参考答案：", "参考答案:")):
        return len(re.findall(r"\d{1,3}\s*[.、)]", stripped)) >= 2
    return False


def _looks_like_option_continuation(line: str) -> bool:
    """Heuristically allow only real option continuations."""
    stripped = line.strip()
    if not stripped:
        return False
    if stripped.startswith(tuple(_ANSWER_MARKERS + _SOLUTION_MARKERS)):
        return False
    if _OPTION_PATTERN.match(stripped):
        return False
    if _detect_question_number(stripped) is not None:
        return False
    if stripped.startswith(("（", "(", "注：", "注:", "说明：", "说明:")):
        return len(stripped) <= 40
    return (
        len(stripped) <= 80
        and not stripped.endswith(("。", "？", "！"))
        and not re.match(r"^[A-Z]\.", stripped)
    )


def _strip_question_number(line: str) -> str:
    """Remove a detected question number prefix from one line."""
    stripped = line.strip()
    for pat in _Q_NO_PATTERNS:
        m = pat.match(stripped)
        if m:
            return stripped[m.end() :].strip()
    return stripped


def _has_following_option_sequence(next_lines: list[str]) -> bool:
    """Return True when nearby following lines clearly start a choice option list."""
    expected_options = ["A", "B", "C", "D", "E", "F"]
    matched_count = 0

    for line in next_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if any(
            stripped.startswith(marker) for marker in _ANSWER_MARKERS + _SOLUTION_MARKERS
        ):
            break
        if _detect_question_number(stripped) is not None:
            break

        option_match = _OPTION_PATTERN.match(stripped)
        if not option_match:
            continue

        option_key = option_match.group(1)
        if option_key != expected_options[matched_count]:
            break

        matched_count += 1
        if matched_count >= 2:
            return True

    return False


def _line_starts_with_marker(line: str, markers: list[str]) -> bool:
    stripped = line.strip()
    return any(stripped.startswith(marker) for marker in markers)


def _inside_answer_or_solution_block(lines: list[str], line_idx: int) -> bool:
    """Return True when a numbered line is inside a nearby answer/solution block."""
    # 答案/解析里经常出现“1. x=2”这类编号，不能当作新题边界。
    for prev_line in reversed(lines[max(0, line_idx - 8) : line_idx]):
        stripped = prev_line.strip()
        if not stripped:
            continue
        if _line_starts_with_marker(stripped, _SOLUTION_MARKERS + _ANSWER_MARKERS):
            return True
        if _STRUCTURED_Q_NO_PATTERN.match(stripped):
            return False
        if _looks_like_global_answer_heading(stripped):
            return True
        if _detect_question_number(stripped) is not None and _BOUNDARY_CUE_PATTERN.search(
            _strip_question_number(stripped)
        ):
            return False
    return False


def _looks_like_question_boundary(line: str, next_lines: list[str]) -> bool:
    """Decide whether a detected number is likely a real question boundary.

     OCR markdown often contains numbered answer keys, option continuations, page
     numbers, and subsection labels. A boundary is accepted when it has a strong
    题号 marker or nearby content contains common math-question cues/options.
    """
    # 题号只是候选信号，必须结合题目语义词或后续 A/B 选项序列确认。
    stripped = line.strip()
    if not stripped:
        return False
    if _OPTION_PATTERN.match(stripped):
        return False
    if _line_starts_with_marker(stripped, _ANSWER_MARKERS + _SOLUTION_MARKERS):
        return False
    if _STRUCTURED_Q_NO_PATTERN.match(stripped):
        return True

    rest = _strip_question_number(stripped)
    if len(rest) < 2:
        return False
    if _BOUNDARY_CUE_PATTERN.search(rest):
        return True
    # 数字题号（含 1. / 1、 / 1 求...）优先要求当前行呈现题目语义。
    # 对以公式、留空等弱题干开头的选择题，允许通过后续 A/B 选项序列确认边界。
    # 仍不再仅凭 `$` / `=` 认定为边界，避免把解析中的 "1. x=2"、答案表编号误切成新题。
    if _NUMBERED_Q_NO_PATTERN.match(stripped):
        return _has_following_option_sequence(next_lines)
    return False


def _validate_boundaries(
    boundaries: list[tuple[int, int]],
    lines: list[str],
) -> list[tuple[int, int]]:
    """Filter noisy boundaries with content and sequence checks."""
    # 连续题号互相增强可信度；孤立、过密或落在答案区的边界会被过滤掉。
    if len(boundaries) <= 1:
        return boundaries

    validated: list[tuple[int, int]] = []
    for i, (line_idx, qno) in enumerate(boundaries):
        prev_qno = boundaries[i - 1][1] if i > 0 else None
        next_qno = boundaries[i + 1][1] if i + 1 < len(boundaries) else None
        prev_line = boundaries[i - 1][0] if i > 0 else None
        next_line = boundaries[i + 1][0] if i + 1 < len(boundaries) else None

        sequential_neighbor = (
            (prev_qno is not None and 0 < qno - prev_qno <= 3)
            or (next_qno is not None and 0 < next_qno - qno <= 3)
            or (prev_qno is not None and qno == 1 and prev_qno > qno)
            or (next_qno is not None and qno == 1 and next_qno > qno)
        )
        enough_body = (
            (next_line - line_idx >= 1)
            if next_line is not None
            else (len(lines) - line_idx >= 1)
        )
        not_too_dense = (
            prev_line is None or line_idx - prev_line > 1 or sequential_neighbor
        )
        looks_like_boundary = _looks_like_question_boundary(
            lines[line_idx], lines[line_idx + 1 : line_idx + 4]
        )
        if (
            enough_body
            and not_too_dense
            and not (
                not _STRUCTURED_Q_NO_PATTERN.match(lines[line_idx])
                and _inside_answer_or_solution_block(lines, line_idx)
                and not looks_like_boundary
            )
            and (looks_like_boundary or sequential_neighbor)
        ):
            validated.append((line_idx, qno))

    return validated


def _detect_question_number(line: str) -> int | None:
    """Try to extract a question number from the start of a line.

    Returns the question number or None.
    """
    stripped = line.strip()
    if not stripped:
        return None

    for pat in _Q_NO_PATTERNS:
        m = pat.match(stripped)
        if m:
            num = int(m.group(1))
            if not _is_false_positive(stripped, num):
                return num
    return None


# ============================================================================
# Field extraction
# ============================================================================


def _extract_options(lines: list[str]) -> tuple[dict[str, str] | None, list[str]]:
    """Extract A/B/C/D options from lines.

    Returns (options_dict, remaining_lines_without_options).
    """
    # 选择题至少识别到两个选项才算 options；否则把这些文本留在题干里，交给人工复核。
    options: dict[str, str] = {}
    remaining: list[str] = []
    current_key: str | None = None

    for line in lines:
        m = _OPTION_PATTERN.match(line.strip())
        if m:
            key = m.group(1)
            value = m.group(2).strip()
            if key in ("A", "B", "C", "D", "E", "F"):
                options[key] = value
                current_key = key
                continue
        elif (
            current_key
            and line.strip()
            and _looks_like_option_continuation(line)
        ):
            # Continuation of previous option
            options[current_key] += " " + line.strip()
            continue

        current_key = None
        remaining.append(line)

    return (options if len(options) >= 2 else None), remaining


def _extract_answer_solution(
    lines: list[str],
) -> tuple[str | None, str | None, list[str]]:
    """Extract answer and solution sections from lines.

    Returns (answer_text, solution_text, stem_lines).
    """
    # 只按明确的“答案/解析/解答”标记拆分，避免凭内容猜测答案导致原文失真。
    answer_text: str | None = None
    solution_text: str | None = None
    stem_lines: list[str] = []

    answer_lines: list[str] = []
    solution_lines: list[str] = []

    mode = "stem"  # stem → answer → solution

    for line in lines:
        stripped = line.strip()

        # Check for answer marker
        if mode in ("stem",) and any(stripped.startswith(m) for m in _ANSWER_MARKERS):
            mode = "answer"
            # Remove the marker prefix
            for marker in _ANSWER_MARKERS:
                if stripped.startswith(marker):
                    rest = stripped[len(marker) :].strip()
                    if rest:
                        answer_lines.append(rest)
                    break
            continue

        # Check for solution marker
        if mode in ("stem", "answer") and any(
            stripped.startswith(m) for m in _SOLUTION_MARKERS
        ):
            mode = "solution"
            for marker in _SOLUTION_MARKERS:
                if stripped.startswith(marker):
                    rest = stripped[len(marker) :].strip()
                    if rest:
                        solution_lines.append(rest)
                    break
            continue

        if mode == "stem":
            stem_lines.append(line)
        elif mode == "answer":
            answer_lines.append(line)
        elif mode == "solution":
            solution_lines.append(line)

    if answer_lines:
        answer_text = "\n".join(answer_lines).strip() or None
    if solution_lines:
        solution_text = "\n".join(solution_lines).strip() or None

    return answer_text, solution_text, stem_lines


def _normalize_display_text(text: str | None) -> str | None:
    """Normalize Markdown escapes that should be visible as plain question text."""
    if text is None:
        return None
    # MinerU escapes fill-in-blank underscores as \_\_\_\_; users should see ____.
    return text.replace(r"\_", "_")


def _normalize_options(options: dict[str, str] | None) -> dict[str, str] | None:
    if options is None:
        return None
    return {key: _normalize_display_text(value) or "" for key, value in options.items()}


def _infer_question_type(
    options: dict[str, str] | None,
    stem: str,
) -> str:
    """Infer question type from content."""
    # 题型推断采用保守规则：有选项优先选择题，其次证明/填空，否则作为解答题草稿。
    if options:
        return "choice"
    # Check for "证明" keyword
    if "证明" in stem:
        return "proof"
    # Check for fill-in-blank markers
    if "___" in stem or "填空" in stem or "（  ）" in stem or "(  )" in stem:
        return "fill_blank"
    # Default to subjective if has content
    if stem.strip():
        return "subjective"
    return "unknown"


def _is_section_heading(line: str) -> bool:
    """Return whether a Markdown line starts a non-question teaching section."""
    stripped = line.strip()
    if not stripped.startswith("#"):
        return False
    return bool(_SECTION_HEADING_PATTERN.match(stripped))


def _find_section_cutoff(lines: list[str]) -> int:
    """Find where a candidate starts swallowing the next teaching section."""
    for idx, line in enumerate(lines[1:], start=1):
        if _is_section_heading(line):
            return idx
    return len(lines)


def _is_non_question_candidate(candidate: QuestionCandidate) -> bool:
    """Filter learning objectives and pure teaching outline items."""
    # 讲义里“学习目标/知识总结”常被题号规则扫到，这里做最后一道非题过滤。
    stem = re.sub(r"\s+", "", candidate.stem_text or "")
    raw = re.sub(r"\s+", "", candidate.raw_markdown or "")
    text = stem or raw
    if not text:
        return True

    learning_prefixes = (
        "理解", "掌握", "了解", "认识", "会用", "能够", "熟悉",
    )
    if len(text) <= 80 and text.startswith(learning_prefixes):
        return True

    if text.startswith(("学习目标", "知识总结")):
        return True

    if _QUESTION_CUE_PATTERN.search(text):
        return False

    return False


# ============================================================================
# Main splitter
# ============================================================================


def split_markdown(markdown_text: str) -> list[QuestionCandidate]:
    """Split a full markdown document into individual question candidates.

    Args:
        markdown_text: Full markdown from MinerU (full.md).

    Returns:
        List of QuestionCandidate instances.
    """
    # 规则切题主要用于测试和 LLM prompt 参考；生产结果仍以 LLM 页切题为主。
    cleaned = clean_markdown(markdown_text)
    lines = cleaned.split("\n")

    # Phase 0: Find document-level answer section boundary.
    # Only standalone headings ("答案" / "参考答案") end the question area;
    # inline "答案：..." / "解析：..." belongs to the current question and must not stop splitting.
    doc_answer_line = len(lines)
    for idx, line in enumerate(lines):
        if _looks_like_global_answer_heading(line):
            doc_answer_line = idx
            break

    # Phase 1: Find question boundaries (only in question area, before global answers)
    question_area = lines[:doc_answer_line]
    boundaries: list[tuple[int, int]] = []  # (line_idx, question_no)

    for idx, line in enumerate(question_area):
        qno = _detect_question_number(line)
        if qno is not None and _looks_like_question_boundary(
            line, question_area[idx + 1 : idx + 4]
        ):
            boundaries.append((idx, qno))

    if not boundaries:
        logger.warning("No question boundaries detected in markdown")
        return []

    # Phase 2: Continuity validation — filter out isolated/dense false detections
    validated = _validate_boundaries(boundaries, lines)

    if not validated:
        logger.warning("All question boundaries filtered out by continuity check")
        return []

    # Phase 3: Extract each question
    candidates: list[QuestionCandidate] = []

    for i, (start_idx, qno) in enumerate(validated):
        # 每个候选题的边界由当前题号到下一个题号；文档级答案区不参与切题。
        end_idx = validated[i + 1][0] if i + 1 < len(validated) else doc_answer_line
        question_lines = lines[start_idx:end_idx]

        # Strip the question number prefix from the first line
        question_lines[0] = _strip_question_number(question_lines[0])

        # Remove trailing blank lines
        while question_lines and not question_lines[-1].strip():
            question_lines.pop()

        if not question_lines:
            continue

        cutoff = _find_section_cutoff(question_lines)
        question_lines = question_lines[:cutoff]

        while question_lines and not question_lines[-1].strip():
            question_lines.pop()

        if not question_lines:
            continue

        raw_md = _normalize_display_text("\n".join(question_lines)) or ""

        # Extract fields
        options, remaining = _extract_options(question_lines)
        answer_text, solution_text, stem_lines = _extract_answer_solution(remaining)

        options = _normalize_options(options)
        answer_text = _normalize_display_text(answer_text)
        solution_text = _normalize_display_text(solution_text)

        stem_text = (_normalize_display_text("\n".join(stem_lines)) or "").strip()
        if not stem_text:
            stem_text = raw_md  # fallback

        q_type = _infer_question_type(options, stem_text)

        candidate = QuestionCandidate(
            question_no=qno,
            raw_markdown=raw_md,
            stem_text=stem_text,
            options_json=options,
            answer_text=answer_text,
            solution_text=solution_text,
            question_type=q_type,
            source_line_start=start_idx,
            source_line_end=start_idx + len(question_lines) - 1,
        )
        if _is_non_question_candidate(candidate):
            continue
        candidates.append(candidate)

    logger.info("Split markdown into %d question candidates", len(candidates))
    return candidates
