"""题目内容的确定性规范化。"""

from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Iterable, Mapping

from app.models.question import QuestionType


_FORMULA_RE = re.compile(r"\$\$(.+?)\$\$|\$(.+?)\$|\\\[(.+?)\\\]|\\\((.+?)\\\)", re.DOTALL)
_OPTION_MARKER_RE = re.compile(r"(?<![A-Za-z0-9])([A-HＡ-Ｈ])\s*[\.．、:)）]\s*")
_QUESTION_NO_RE = re.compile(r"^\s*(?:(?:第\s*)?([^\s.．、)）]+)\s*[.．、)）]\s*)")
_ANSWER_LABEL_PATTERN = r"(?:参考答案|答案与解析|答案解析|试题解析|答案|解析|分析|详解|解答)"
_ANSWER_SECTION_START_RE = re.compile(
    rf"(?mi)(?:^[^\S\n]*(?:#{{1,6}}[^\S\n]*)?|(?<=[^\S\n]))"
    rf"(?:(?:\*\*|__)[^\S\n]*)?(?:"
    rf"【{_ANSWER_LABEL_PATTERN}】(?:\*\*|__)?[^\S\n]*[:：]?"
    rf"|{_ANSWER_LABEL_PATTERN}(?:\*\*|__)?[^\S\n]*[:：](?:\*\*|__)?"
    rf"|{_ANSWER_LABEL_PATTERN}(?:\*\*|__)?[^\S\n]*(?=$)"
    rf")"
)
_ANSWER_LABEL_RE = re.compile(_ANSWER_LABEL_PATTERN)

_ORIGINAL_NUMBER_RE = re.compile(
    r"^(?P<prefix>[ \t]*)(?P<number>[0-9]{1,3})[ \t]*[.．、)）](?![ \t]*[0-9])[ \t]*"
)


def strip_original_question_no(value: str, question_no: str | None) -> str:
    """仅在题干开头题号与独立原卷题号一致时移除，不触碰原文证据。"""
    if not question_no or re.fullmatch(r"[0-9]{1,3}", question_no) is None:
        return value
    match = _ORIGINAL_NUMBER_RE.match(value)
    if match is None or match.group("number") != question_no or not value[match.end() :].strip():
        return value
    return match.group("prefix") + value[match.end() :]


@dataclass(frozen=True)
class NormalizedQuestion:
    """规范化后的题目内容：题型、题干、选项与公式。"""
    question_type: QuestionType
    stem: str
    options: tuple[str, ...]
    formulas: tuple[str, ...]


def normalize_question(content: Mapping[str, object], *, strip_leading_number: bool = True) -> NormalizedQuestion:
    """把原始题目内容规范化为题型、题干、选项与公式。"""
    stem = _text(content.get("stem") or content.get("stem_text") or "")
    body = question_body(stem)
    options = normalize_options(content.get("options") or content.get("options_json"))
    formula_value = None if body != stem else content.get("formulas")
    formulas = normalize_formulas(formula_value, fallback_text=body)
    return NormalizedQuestion(
        question_type=normalize_question_type(content.get("question_type") or content.get("type"), body, options),
        stem=normalize_stem(body, strip_leading_number=strip_leading_number),
        options=options,
        formulas=formulas,
    )


def normalize_question_type(value: object, stem: str = "", options: Iterable[str] = ()) -> QuestionType:
    """按别名或题干特征推断题型，无法判断时返回 unknown。"""
    stem = question_body(stem)
    raw = _text(value).lower().replace("-", "_").replace(" ", "_")
    aliases = {
        "choice": QuestionType.choice,
        "选择题": QuestionType.choice,
        "单选题": QuestionType.choice,
        "多选题": QuestionType.choice,
        "single_choice": QuestionType.choice,
        "multiple_choice": QuestionType.choice,
        "fill_blank": QuestionType.fill_blank,
        "填空题": QuestionType.fill_blank,
        "subjective": QuestionType.subjective,
        "解答题": QuestionType.subjective,
        "proof": QuestionType.proof,
        "证明题": QuestionType.proof,
        "unknown": QuestionType.unknown,
    }
    if raw in aliases:
        return aliases[raw]
    if tuple(options):
        return QuestionType.choice
    if "证明" in stem:
        return QuestionType.proof
    if "____" in stem or "填空" in stem:
        return QuestionType.fill_blank
    return QuestionType.unknown


def normalize_stem(value: str, *, strip_leading_number: bool = True) -> str:
    """规范化题干：统一字符、去题号、截断选项并压缩空白。"""
    text = unicodedata.normalize("NFKC", value).replace("\r\n", "\n").replace("\r", "\n")
    text = question_body(text)
    if strip_leading_number:
        text = _QUESTION_NO_RE.sub("", text, count=1)
    option_markers = list(_OPTION_MARKER_RE.finditer(text))
    if option_markers:
        text = text[: option_markers[0].start()]
    text = _FORMULA_RE.sub(_normalize_formula_match, text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def normalize_options(value: object) -> tuple[str, ...]:
    """把字典、文本或序列形式的选项规范化为非空元组。"""
    if value is None:
        return ()
    if isinstance(value, Mapping):
        items = [value[key] for key in sorted(value, key=lambda item: str(item))]
    elif isinstance(value, str):
        text = question_body(unicodedata.normalize("NFKC", value))
        matches = list(_OPTION_MARKER_RE.finditer(text))
        items = [
            text[match.end() : matches[index + 1].start() if index + 1 < len(matches) else len(text)]
            for index, match in enumerate(matches)
        ]
    else:
        items = list(value) if isinstance(value, Iterable) else [value]
    normalized = [_normalize_option(_text(item)) for item in items]
    return tuple(item for item in normalized if item)


def normalize_formulas(value: object, *, fallback_text: str = "") -> tuple[str, ...]:
    """把各种形式的公式输入规范化为非空元组，缺省时从题干提取。"""
    if value is None:
        items = [next(group for group in match if group) for match in _FORMULA_RE.findall(question_body(fallback_text))]
    elif isinstance(value, Mapping):
        items = [value[key] for key in sorted(value, key=lambda item: str(item))]
    elif isinstance(value, str):
        items = [value]
    else:
        items = list(value) if isinstance(value, Iterable) else [value]
    return tuple(_normalize_formula(_text(item)) for item in items if _normalize_formula(_text(item)))


def extract_options(markdown: str) -> tuple[str, ...]:
    """从 Markdown 题干中提取并规范化选项。"""
    return normalize_options(markdown)


def extract_formulas(markdown: str) -> tuple[str, ...]:
    """从 Markdown 文本中提取并规范化公式。"""
    return normalize_formulas(None, fallback_text=markdown)


def answer_section_start(value: str) -> int | None:
    """返回答案区在文本中的起始位置，未找到时返回 None。"""
    match = _ANSWER_SECTION_START_RE.search(value)
    return match.start() if match else None


def question_body(value: str) -> str:
    """截取答案区之前的题面部分。"""
    start = answer_section_start(value)
    return value[:start] if start is not None else value


def extract_answer_solution(value: str) -> tuple[str | None, str | None]:
    """只提取原文有明确标签的答案与解析，不推断缺失字段。"""

    matches = list(_ANSWER_SECTION_START_RE.finditer(value))
    answer: str | None = None
    solution_parts: list[tuple[str, str]] = []
    for index, match in enumerate(matches):
        label_match = _ANSWER_LABEL_RE.search(match.group())
        if label_match is None:
            continue
        label = label_match.group()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(value)
        content = value[match.end() : end].strip()
        if not content:
            continue
        if label in {"答案", "参考答案"} and answer is None:
            answer = content
        elif label in {"解析", "试题解析", "分析", "详解", "解答", "答案解析", "答案与解析"}:
            solution_parts.append((label, content))
    if len(solution_parts) == 1:
        return answer, solution_parts[0][1]
    solution = "\n\n".join(f"【{label}】{content}" for label, content in solution_parts)
    return answer, solution or None


def _normalize_formula(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).strip()
    return re.sub(r"\s+", "", text)


def _normalize_formula_match(match: re.Match[str]) -> str:
    value = next(group for group in match.groups() if group is not None)
    return f"${_normalize_formula(value)}$"


def _normalize_option(value: str) -> str:
    text = _collapse(value)
    return re.sub(r"^[A-H]\s*[.、:)）]\s*", "", text)


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def _text(value: object) -> str:
    return "" if value is None else str(value)
