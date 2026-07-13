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
_ANSWER_LABEL_PATTERN = r"(?:参考答案|答案(?:与解析)?|答案解析|解析|试题解析|解答)"
_ANSWER_SECTION_START_RE = re.compile(
    rf"(?mi)(?:"
    rf"^[^\S\n]*(?:#{{1,6}}[^\S\n]*)?(?:(?:\*\*|__)[^\S\n]*)?"
    rf"{_ANSWER_LABEL_PATTERN}[^\S\n]*(?:(?:\*\*|__)[^\S\n]*)?(?=$|[:：])"
    rf"|(?<=[^\S\n])(?:(?:\*\*|__)[^\S\n]*)?{_ANSWER_LABEL_PATTERN}"
    rf"[^\S\n]*(?:(?:\*\*|__)[^\S\n]*)?[:：]"
    rf")"
)


@dataclass(frozen=True)
class NormalizedQuestion:
    question_type: QuestionType
    stem: str
    options: tuple[str, ...]
    formulas: tuple[str, ...]


def normalize_question(content: Mapping[str, object]) -> NormalizedQuestion:
    stem = _text(content.get("stem") or content.get("stem_text") or "")
    question_body = _without_answer_section(stem)
    options = normalize_options(content.get("options") or content.get("options_json"))
    formulas = normalize_formulas(content.get("formulas"), fallback_text=question_body)
    return NormalizedQuestion(
        question_type=normalize_question_type(content.get("question_type") or content.get("type"), stem, options),
        stem=normalize_stem(stem),
        options=options,
        formulas=formulas,
    )


def normalize_question_type(value: object, stem: str = "", options: Iterable[str] = ()) -> QuestionType:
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


def normalize_stem(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).replace("\r\n", "\n").replace("\r", "\n")
    text = _without_answer_section(text)
    text = _QUESTION_NO_RE.sub("", text, count=1)
    option_markers = list(_OPTION_MARKER_RE.finditer(text))
    if option_markers:
        text = text[: option_markers[0].start()]
    text = _FORMULA_RE.sub(_normalize_formula_match, text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def normalize_options(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, Mapping):
        items = [value[key] for key in sorted(value, key=lambda item: str(item))]
    elif isinstance(value, str):
        text = _without_answer_section(unicodedata.normalize("NFKC", value))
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
    if value is None:
        items = [next(group for group in match if group is not None) for match in _FORMULA_RE.findall(fallback_text)]
    elif isinstance(value, Mapping):
        items = [value[key] for key in sorted(value, key=lambda item: str(item))]
    elif isinstance(value, str):
        items = [value]
    else:
        items = list(value) if isinstance(value, Iterable) else [value]
    return tuple(_normalize_formula(_text(item)) for item in items if _normalize_formula(_text(item)))


def extract_options(markdown: str) -> tuple[str, ...]:
    return normalize_options(markdown)


def extract_formulas(markdown: str) -> tuple[str, ...]:
    return normalize_formulas(None, fallback_text=markdown)


def answer_section_start(value: str) -> int | None:
    match = _ANSWER_SECTION_START_RE.search(value)
    return match.start() if match else None


def _normalize_formula(value: str) -> str:
    text = unicodedata.normalize("NFKC", value).strip()
    return re.sub(r"\s+", "", text)


def _normalize_formula_match(match: re.Match[str]) -> str:
    value = next(group for group in match.groups() if group is not None)
    return f"${_normalize_formula(value)}$"


def _normalize_option(value: str) -> str:
    text = _collapse(value)
    return re.sub(r"^[A-H]\s*[.、:)）]\s*", "", text)


def _without_answer_section(value: str) -> str:
    start = answer_section_start(value)
    return value[:start] if start is not None else value


def _collapse(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", value)).strip()


def _text(value: object) -> str:
    return "" if value is None else str(value)
