"""题目内容的确定性规范化。"""

from __future__ import annotations

from dataclasses import dataclass
import re
import unicodedata
from typing import Iterable, Mapping

from app.models.question import QuestionType


_FORMULA_RE = re.compile(r"\$\$(.+?)\$\$|\$(.+?)\$|\\\[(.+?)\\\]|\\\((.+?)\\\)", re.DOTALL)
_OPTION_RE = re.compile(r"(?m)^\s*([A-HＡ-Ｈ])\s*[\.．、:)）]\s*(.+?)(?=\n\s*[A-HＡ-Ｈ]\s*[\.．、:)）]|\Z)", re.DOTALL)
_QUESTION_NO_RE = re.compile(r"^\s*(?:(?:第\s*)?([^\s.．、)）]+)\s*[.．、)）]\s*)")


@dataclass(frozen=True)
class NormalizedQuestion:
    question_type: QuestionType
    stem: str
    options: tuple[str, ...]
    formulas: tuple[str, ...]


def normalize_question(content: Mapping[str, object]) -> NormalizedQuestion:
    stem = _text(content.get("stem") or content.get("stem_text") or "")
    options = normalize_options(content.get("options") or content.get("options_json"))
    formulas = normalize_formulas(content.get("formulas"), fallback_text=stem)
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
    text = _QUESTION_NO_RE.sub("", text, count=1)
    text = _OPTION_RE.sub("", text)
    text = _FORMULA_RE.sub(_normalize_formula_match, text)
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def normalize_options(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, Mapping):
        items = [value[key] for key in sorted(value, key=lambda item: str(item))]
    elif isinstance(value, str):
        matches = _OPTION_RE.findall(value)
        items = [body for _label, body in matches]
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
