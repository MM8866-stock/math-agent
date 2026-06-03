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
from typing import Any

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


# ============================================================================
# Cleaning layer
# ============================================================================

def clean_markdown(text: str) -> str:
    """Normalize line endings, punctuation, and strip noise blocks."""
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

# 4 patterns for question number detection
_Q_NO_PATTERNS = [
    # Pattern 1: "1." / "1、" / "1)" at start of line
    re.compile(r"^(\d{1,3})[.、)\s．]\s*"),
    # Pattern 2: "第1题" / "第 1 题"
    re.compile(r"^第\s*(\d{1,3})\s*题[.、\s]?\s*"),
    # Pattern 3: "例1" / "例 1" / "例题1"
    re.compile(r"^(?:例|例题)\s*(\d{1,3})[.、\s]?\s*"),
    # Pattern 4: "变式1" / "变式 1" / "变式训练1"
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
_OPTION_PATTERN = re.compile(r"^([A-F])[.、)\s．]\s*(.*)", re.DOTALL)

# Answer section markers
_ANSWER_MARKERS = [
    "答案：", "答案:", "参考答案：", "参考答案:",
    "故答案为", "答案是", "答案选",
]

# Solution section markers
_SOLUTION_MARKERS = [
    "解析：", "解析:", "解：", "详解：", "解答：",
    "证明：", "【解析】", "【解答】", "【分析】",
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
    stripped = line.strip()
    for pat in _FALSE_POSITIVE_PATTERNS:
        if pat.match(stripped):
            return True
    # Filter: very large numbers unlikely to be question numbers
    if num > 500:
        return True
    return False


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
        elif current_key and line.strip() and not any(
            line.strip().startswith(marker) for marker in _ANSWER_MARKERS + _SOLUTION_MARKERS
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
                    rest = stripped[len(marker):].strip()
                    if rest:
                        answer_lines.append(rest)
                    break
            continue

        # Check for solution marker
        if mode in ("stem", "answer") and any(stripped.startswith(m) for m in _SOLUTION_MARKERS):
            mode = "solution"
            for marker in _SOLUTION_MARKERS:
                if stripped.startswith(marker):
                    rest = stripped[len(marker):].strip()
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
    cleaned = clean_markdown(markdown_text)
    lines = cleaned.split("\n")

    # Phase 0: Find document-level answer/solution section boundary.
    # Lines after this boundary are NOT treated as new questions.
    doc_answer_line = len(lines)  # default: no answer section found
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if any(stripped.startswith(m) for m in _ANSWER_MARKERS):
            doc_answer_line = idx
            break
        if stripped in ("答案", "参考答案") or stripped.startswith("答案：") or stripped.startswith("参考答案："):
            doc_answer_line = idx
            break
    # Also check for a solution section that starts before any answer section
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "解析：" or stripped == "解析" or stripped.startswith("解析："):
            if idx < doc_answer_line:
                doc_answer_line = idx
            break

    # Phase 1: Find question boundaries (only in question area, before answers)
    question_area = lines[:doc_answer_line]
    boundaries: list[tuple[int, int]] = []  # (line_idx, question_no)

    for idx, line in enumerate(question_area):
        qno = _detect_question_number(line)
        if qno is not None:
            boundaries.append((idx, qno))

    if not boundaries:
        logger.warning("No question boundaries detected in markdown")
        return []

    # Phase 2: Continuity validation — filter out isolated single detections
    validated: list[tuple[int, int]] = []
    for i, (line_idx, qno) in enumerate(boundaries):
        # Keep if: first/last boundary, or has consecutive neighbors
        if i == 0 or i == len(boundaries) - 1:
            validated.append((line_idx, qno))
            continue
        prev_qno = boundaries[i - 1][1]
        next_qno = boundaries[i + 1][1]
        # Keep if within ±3 of a neighbor
        if abs(qno - prev_qno) <= 3 or abs(qno - next_qno) <= 3:
            validated.append((line_idx, qno))

    if not validated:
        logger.warning("All question boundaries filtered out by continuity check")
        return []

    # Phase 3: Extract each question
    candidates: list[QuestionCandidate] = []

    for i, (start_idx, qno) in enumerate(validated):
        end_idx = validated[i + 1][0] if i + 1 < len(validated) else len(lines)
        question_lines = lines[start_idx:end_idx]

        # Strip the question number prefix from the first line
        first_line = question_lines[0].strip()
        for pat in _Q_NO_PATTERNS:
            m = pat.match(first_line)
            if m:
                first_line = first_line[m.end():].strip()
                break
        question_lines[0] = first_line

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
