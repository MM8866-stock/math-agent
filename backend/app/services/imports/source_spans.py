"""Verified source-unit spans for the structured LLM split contract.

The model is allowed to name boundaries only.  This module is intentionally
pure: it never reads an artifact, follows an image URL, or writes candidates.
Python ``str`` indices are Unicode code-point indices, which is the coordinate
system used throughout this file (and deliberately not browser UTF-16 units).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from collections import Counter
import hashlib
import json
from pathlib import PurePosixPath
import re
from typing import Any, Iterable, Mapping
import unicodedata
from urllib.parse import unquote, urlsplit

from pydantic import ValidationError

from app.llm.contracts import (
    MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES,
    ProductionSplitDocument,
    SourceRange,
    parse_production_split_document,
)
from app.services.questions.normalization import (
    extract_formulas,
    extract_options,
    normalize_question,
    strip_original_question_no,
)


_IMAGE_RE = re.compile(r"!\[[^]]*]\(([^)\s]+)(?:\s+[^)]*)?\)")
_NUMBER_TOKEN = r"(?:[0-9]{1,9}|[一二三四五六七八九十百千万零〇两]{1,12})"
_SOURCE_NUMBER_LABELS = (
    re.compile(rf"^第\s*({_NUMBER_TOKEN})\s*题"),
    re.compile(rf"^\(\s*({_NUMBER_TOKEN})\s*\)"),
    re.compile(rf"^({_NUMBER_TOKEN})\s*(?:[.:](?![0-9])|[、)])"),
)
_ANSWER_NUMBER_LABEL = re.compile(
    rf"^Ans(?:wer)?\s*({_NUMBER_TOKEN})(?=$|\s|[.:](?![0-9])|[、)])", re.IGNORECASE
)


class SourceSpanValidationError(ValueError):
    """A safe, machine-readable validation failure (without source text)."""

    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class SourceUnit:
    """切题输入的最小来源单元：原文片段、绝对偏移与已核验的页/块/图引用。"""
    unit_id: str
    absolute_start: int
    raw_text: str
    verified_page_ids: tuple[int, ...] = ()
    verified_block_ids: tuple[str, ...] = ()
    verified_figure_artifact_ids: tuple[str, ...] = ()
    artifact_id: str | None = None


@dataclass(frozen=True)
class SourceManifest:
    """一次导入的源单元清单：源文件摘要、单元版本与配图产物映射。"""
    artifact_id: str | None
    source_sha256: str
    unit_version: str
    units: tuple[SourceUnit, ...]
    image_artifacts: Mapping[str, str] = field(default_factory=dict)

    def to_prompt_payload(self) -> dict[str, object]:
        """Return the exact units that may be included in an LLM user message."""

        return {
            "source_unit_version": self.unit_version,
            "units": [
                {
                    "unit_id": unit.unit_id,
                    "raw_text": unit.raw_text,
                    "absolute_start": unit.absolute_start,
                }
                for unit in self.units
            ],
        }


@dataclass(frozen=True)
class ResolvedRange:
    """解析到源单元的文本区间：绝对起止、所属单元与产物引用。"""
    source_range: SourceRange
    start: int
    end: int
    artifact_id: str | None
    text: str
    unit_ids: tuple[str, ...]


@dataclass(frozen=True)
class ValidatedSplitSpans:
    """校验通过的切题区间集合：逐题范围、共享上下文与未匹配区间。"""
    document: ProductionSplitDocument
    question_ranges: Mapping[str, Mapping[str, ResolvedRange | None]]
    shared_contexts: Mapping[str, ResolvedRange]
    excluded_ranges: tuple[ResolvedRange, ...]
    unmatched_answer_ranges: tuple[ResolvedRange, ...]
    coverage_gaps: tuple[tuple[int, int], ...] = ()
    unmatched_answer_question_numbers: tuple[str | None, ...] = ()
    question_numbers: Mapping[str, str | None] = field(default_factory=dict)


@dataclass(frozen=True)
class SplitValidationScope:
    """Server-owned production window; never accepted from a public request.

    The full immutable manifest remains authoritative for coordinates. Only
    visibility and core coverage differ from the default whole-source sandbox.
    """

    visible_ranges: tuple[tuple[int, int], ...]
    core_range: tuple[int, int]
    registered_contexts: Mapping[str, SourceRange] = field(default_factory=dict)
    occupied_ranges: tuple[tuple[int, int], ...] = ()


def build_source_units(
    markdown: str,
    content_list: list[object] | None = None,
    image_artifacts: Mapping[str, object] | None = None,
    *,
    artifact_id: str | None = None,
) -> SourceManifest:
    """Build an immutable manifest without normalising text or line endings.

    Content-list blocks are used only when their exact concatenation reproduces
    markdown. Otherwise exact, newline-preserving lines are the units; fuzzy text
    matching would make offsets unverifiable.
    """

    if not isinstance(markdown, str):
        raise TypeError("markdown must be a string")
    blocks = list(_content_blocks(content_list or []))
    text_parts = [block[0] for block in blocks]
    if not blocks or "".join(text_parts) != markdown:
        blocks = [
            (line, None, None) for line in markdown.splitlines(keepends=True) or [""]
        ]
    local_images = _local_image_artifacts(
        image_artifacts or {}, source_artifact_id=artifact_id
    )
    units = []
    cursor = 0
    for index, (text, page, block_id) in enumerate(blocks, start=1):
        units.append(
            SourceUnit(
                unit_id=f"u{index:06d}",
                absolute_start=cursor,
                raw_text=text,
                artifact_id=artifact_id,
                verified_page_ids=(page,) if page is not None else (),
                verified_block_ids=(block_id,) if block_id else (),
                verified_figure_artifact_ids=tuple(
                    dict.fromkeys(
                        local_images[path]
                        for path in _image_paths(text)
                        if path in local_images
                    )
                ),
            )
        )
        cursor += len(text)
    return SourceManifest(
        artifact_id=artifact_id,
        source_sha256=hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
        unit_version="source-unit-v1",
        units=tuple(units),
        image_artifacts=local_images,
    )


def validate_split_spans(
    manifest: SourceManifest,
    payload: ProductionSplitDocument | str | bytes | bytearray | Mapping[str, Any],
    *,
    scope: SplitValidationScope | None = None,
) -> ValidatedSplitSpans:
    """Strictly parse and prove every model-supplied boundary against source."""

    return _validate_document(manifest, _parse_payload(payload), scope=scope)


def _validate_document(manifest, document, *, scope=None) -> ValidatedSplitSpans:
    unit_by_id = {unit.unit_id: unit for unit in manifest.units}
    if len(unit_by_id) != len(manifest.units) or not unit_by_id:
        raise SourceSpanValidationError(
            "SPLIT_SOURCE_INVALID", "invalid source manifest"
        )
    ordered = sorted(manifest.units, key=lambda unit: unit.absolute_start)
    _validate_manifest_layout(ordered)

    def resolve(value):
        result = _resolve(manifest, unit_by_id, value)
        if scope is not None and not any(
            start <= result.start < result.end <= end
            for start, end in scope.visible_ranges
        ):
            raise SourceSpanValidationError("SPLIT_SOURCE_INVALID", "range is not visible")
        return result

    question_ranges: dict[str, dict[str, ResolvedRange | None]] = {}
    shared = {
        key: resolve(value) for key, value in (scope.registered_contexts.items() if scope else ())
    }
    occupied: list[tuple[int, int, str]] = []
    question_ids: set[str] = set()
    referenced_context_ids: set[str] = set()
    for context in document.shared_contexts:
        if context.id in shared:
            raise SourceSpanValidationError(
                "SPLIT_SOURCE_INVALID", "duplicate shared context"
            )
        resolved = resolve(context.range)
        shared[context.id] = resolved
        occupied.append((resolved.start, resolved.end, "shared"))
    for question in document.questions:
        if question.id in question_ids:
            raise SourceSpanValidationError(
                "SPLIT_SOURCE_INVALID", "duplicate question id"
            )
        question_ids.add(question.id)
        referenced_context_ids.update(question.shared_context_ids)
        if len(set(question.shared_context_ids)) != len(
            question.shared_context_ids
        ) or any(
            context_id not in shared for context_id in question.shared_context_ids
        ):
            raise SourceSpanValidationError(
                "SPLIT_SOURCE_INVALID", "unknown shared context"
            )
        ranges = {
            "stem": resolve(question.stem_range),
            "answer": resolve(question.answer_range)
            if question.answer_range
            else None,
            "solution": resolve(question.solution_range)
            if question.solution_range
            else None,
        }
        question_ranges[question.id] = ranges
        for name, resolved in ranges.items():
            if resolved is not None:
                occupied.append(
                    (resolved.start, resolved.end, f"question:{question.id}:{name}")
                )
        if not question.complete:
            raise SourceSpanValidationError("SPLIT_BOUNDARY_INCOMPLETE")
    if scope is None and set(shared) - referenced_context_ids:
        raise SourceSpanValidationError(
            "SPLIT_SOURCE_INVALID", "shared context is not referenced by a question"
        )
    excluded = tuple(
        resolve(item.range) for item in document.excluded_ranges
    )
    unmatched = tuple(
        resolve(item.range)
        for item in document.unmatched_answer_ranges
    )
    occupied.extend((item.start, item.end, "excluded") for item in excluded)
    occupied.extend((item.start, item.end, "unmatched") for item in unmatched)
    if scope is not None:
        declared_shared = {
            (start, end) for start, end, kind in occupied if kind == "shared"
        }
        occupied.extend(
            (shared[key].start, shared[key].end, "shared")
            for key in scope.registered_contexts
            if (shared[key].start, shared[key].end) not in declared_shared
        )
    _assert_non_overlapping(occupied)
    coverage = list(occupied)
    if scope is not None:
        coverage.extend((start, end, "readonly") for start, end in scope.occupied_ranges)
    gaps = _coverage_gaps(manifest, coverage)
    if scope is not None:
        start, end = scope.core_range
        gaps = tuple(
            (max(start, a), min(end, b)) for a, b in gaps
            if max(start, a) < min(end, b) and _slice(manifest, max(start, a), min(end, b)).strip()
        )
    if gaps:
        raise SourceSpanValidationError(
            "SPLIT_COVERAGE_GAP", "unexplained non-whitespace source"
        )
    if scope is None:
        question_numbers, remaining, remaining_numbers = _associate_source_answers(
            question_ranges, unmatched
        )
    else:
        question_numbers = {key: _source_number(ranges["stem"].text) for key, ranges in question_ranges.items()}
        remaining = unmatched
        remaining_numbers = tuple(_source_number(value.text, answer=True) for value in unmatched)
    return ValidatedSplitSpans(
        document,
        question_ranges,
        shared,
        excluded,
        remaining,
        unmatched_answer_question_numbers=remaining_numbers,
        question_numbers=question_numbers,
    )


def reconstruct_questions(
    manifest: SourceManifest, spans: ValidatedSplitSpans
) -> list[dict[str, object]]:
    """Rebuild preview text exclusively by slicing verified source units."""

    contexts = {key: value.text for key, value in spans.shared_contexts.items()}
    questions: list[dict[str, object]] = []
    ordered_questions = sorted(
        spans.document.questions,
        key=lambda item: spans.question_ranges[item.id]["stem"].start,
    )
    for question in ordered_questions:
        ranges = spans.question_ranges[question.id]
        stem = ranges["stem"].text if ranges["stem"] else ""
        normalized = normalize_question(
            {
                "stem": strip_original_question_no(stem, spans.question_numbers.get(question.id)),
                "options": extract_options(stem),
                "formulas": extract_formulas(stem),
            },
            strip_leading_number=False,
        )
        if not normalized.stem:
            raise SourceSpanValidationError(
                "SPLIT_SOURCE_INVALID", "question body is empty"
            )
        source_ranges = {
            "stem": _range_dict(ranges["stem"]),
            "answer": _range_dict(ranges["answer"]),
            "solution": _range_dict(ranges["solution"]),
            "shared_context": [
                _range_dict(spans.shared_contexts[item])
                for item in question.shared_context_ids
            ],
        }
        all_ranges = [value for value in ranges.values() if value is not None]
        all_ranges.extend(
            spans.shared_contexts[item] for item in question.shared_context_ids
        )
        unit_ids = {unit_id for value in all_ranges for unit_id in value.unit_ids}
        source_units = [unit for unit in manifest.units if unit.unit_id in unit_ids]
        figure_paths = tuple(
            path for value in all_ranges for path in _image_paths(value.text)
        )
        missing_images = [
            path for path in figure_paths if path not in manifest.image_artifacts
        ]
        questions.append(
            {
                "id": question.id,
                "number": spans.question_numbers.get(question.id),
                "stem": normalized.stem,
                "options": list(normalized.options),
                "formulas": list(normalized.formulas),
                "answer": ranges["answer"].text if ranges["answer"] else None,
                "explanation": ranges["solution"].text if ranges["solution"] else None,
                "shared_context": [
                    contexts[item] for item in question.shared_context_ids
                ],
                "source_ranges": source_ranges,
                "markdown_span": {
                    "start": ranges["stem"].start,
                    "end": ranges["stem"].end,
                },
                "source_page_ids": sorted(
                    {page for unit in source_units for page in unit.verified_page_ids}
                ),
                "source_block_ids": list(
                    dict.fromkeys(
                        block
                        for unit in source_units
                        for block in unit.verified_block_ids
                    )
                ),
                "figure_artifact_ids": list(
                    dict.fromkeys(
                        manifest.image_artifacts[path]
                        for path in figure_paths
                        if path in manifest.image_artifacts
                    )
                ),
                "requires_manual_review": bool(missing_images),
                "source_quality_issues": ["missing_local_image_artifact"]
                if missing_images
                else [],
            }
        )
    return questions


def _source_number(text: str, *, answer: bool = False) -> str | None:
    """Recognize explicit source labels; unknown forms stay unassociated.

    Only the temporary label view is NFKC-normalized. Raw units and their
    code-point offsets never change. A model's question_no is not evidence.
    A bare numeric answer (or '答案：42') is not a question identifier.
    """

    label = unicodedata.normalize("NFKC", text).lstrip()
    label = re.sub(r"^#{1,6}[ \t]+", "", label)
    if answer:
        match = _ANSWER_NUMBER_LABEL.match(label)
        if match:
            return match.group(1)
        for prefix in ("【参考答案】", "【答案】", "参考答案", "答案"):
            if label.startswith(prefix):
                label = label[len(prefix) :].lstrip()
                break
    for pattern in _SOURCE_NUMBER_LABELS:
        match = pattern.match(label)
        if match:
            return match.group(1)
    return None


def _associate_source_answers(
    question_ranges: dict[str, dict[str, ResolvedRange | None]],
    unmatched: tuple[ResolvedRange, ...],
) -> tuple[dict[str, str | None], tuple[ResolvedRange, ...], tuple[str | None, ...]]:
    """Apply the same source-bound uniqueness proof to every answer entry."""

    question_numbers = {
        question_id: _source_number(ranges["stem"].text)
        for question_id, ranges in question_ranges.items()
    }
    entries: list[tuple[ResolvedRange, str | None, str | None]] = []
    for question_id, ranges in question_ranges.items():
        direct = ranges["answer"]
        if direct is not None:
            entries.append(
                (direct, _source_number(direct.text, answer=True), question_id)
            )
        # A direct model link is not an exemption. It must earn its association
        # alongside all other direct/unmatched ranges after coverage is proved.
        ranges["answer"] = None
    entries.extend(
        (value, _source_number(value.text, answer=True), None) for value in unmatched
    )
    question_counts = Counter(question_numbers.values())
    answer_counts = Counter(number for _value, number, _owner in entries)
    questions_by_number = {
        number: question_id for question_id, number in question_numbers.items()
    }
    remaining, remaining_numbers = [], []
    for value, number, owner in sorted(entries, key=lambda entry: entry[0].start):
        question_id = questions_by_number.get(number)
        if (
            number is not None
            and question_counts[number] == answer_counts[number] == 1
            and question_id is not None
            and owner in {None, question_id}
        ):
            question_ranges[question_id]["answer"] = value
        else:
            remaining.append(value)
            remaining_numbers.append(number)
    return question_numbers, tuple(remaining), tuple(remaining_numbers)


def _parse_payload(
    payload: ProductionSplitDocument | str | bytes | bytearray | Mapping[str, Any],
) -> ProductionSplitDocument:
    try:
        if isinstance(payload, ProductionSplitDocument):
            payload = payload.model_dump(mode="json")
        if isinstance(payload, Mapping):
            encoded = json.dumps(
                payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")
            ).encode("utf-8")
        else:
            encoded = (
                payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
            )
    except (TypeError, ValueError, RecursionError):
        raise SourceSpanValidationError("SPLIT_SCHEMA_INVALID") from None
    if len(encoded) > MAX_PRODUCTION_SPLIT_PAYLOAD_BYTES:
        raise SourceSpanValidationError("OUTPUT_TRUNCATED")
    try:
        return parse_production_split_document(encoded)
    except (ValidationError, ValueError, RecursionError):
        # Never classify by the validator's string representation: it embeds
        # arbitrary provider-authored values and must not escape via __cause__.
        raise SourceSpanValidationError("SPLIT_SCHEMA_INVALID") from None


def _resolve(
    manifest: SourceManifest, units: Mapping[str, SourceUnit], value: SourceRange
) -> ResolvedRange:
    start_unit, end_unit = units.get(value.start_unit_id), units.get(value.end_unit_id)
    if start_unit is None or end_unit is None:
        raise SourceSpanValidationError("SPLIT_SOURCE_INVALID", "unknown source unit")
    if start_unit.artifact_id != end_unit.artifact_id:
        raise SourceSpanValidationError("SPLIT_SOURCE_INVALID", "cross-artifact range")
    if value.start_offset > len(start_unit.raw_text) or value.end_offset > len(
        end_unit.raw_text
    ):
        raise SourceSpanValidationError("SPLIT_SOURCE_INVALID", "offset out of bounds")
    start, end = (
        start_unit.absolute_start + value.start_offset,
        end_unit.absolute_start + value.end_offset,
    )
    if start >= end:
        raise SourceSpanValidationError(
            "SPLIT_SOURCE_INVALID", "empty or reversed range"
        )
    covered_units = tuple(
        unit
        for unit in manifest.units
        if unit.absolute_start < end
        and unit.absolute_start + len(unit.raw_text) > start
    )
    if any(unit.artifact_id != start_unit.artifact_id for unit in covered_units):
        raise SourceSpanValidationError("SPLIT_SOURCE_INVALID", "cross-artifact range")
    text = _slice(manifest, start, end)
    return ResolvedRange(
        value,
        start,
        end,
        start_unit.artifact_id,
        text,
        tuple(unit.unit_id for unit in covered_units),
    )


def _slice(manifest: SourceManifest, start: int, end: int) -> str:
    return "".join(
        unit.raw_text[
            max(0, start - unit.absolute_start) : min(
                len(unit.raw_text), end - unit.absolute_start
            )
        ]
        for unit in sorted(manifest.units, key=lambda item: item.absolute_start)
        if unit.absolute_start < end
        and unit.absolute_start + len(unit.raw_text) > start
    )


def _assert_non_overlapping(occupied: Iterable[tuple[int, int, str]]) -> None:
    previous_end = -1
    for start, end, _kind in sorted(occupied):
        if start < previous_end:
            raise SourceSpanValidationError("OVERLAPPING_RANGES")
        previous_end = max(previous_end, end)


def _coverage_gaps(
    manifest: SourceManifest, occupied: Iterable[tuple[int, int, str]]
) -> tuple[tuple[int, int], ...]:
    intervals = sorted((start, end) for start, end, _kind in occupied)
    source = "".join(
        unit.raw_text
        for unit in sorted(manifest.units, key=lambda item: item.absolute_start)
    )
    cursor, gaps = 0, []
    for start, end in intervals + [(len(source), len(source))]:
        if start > cursor and source[cursor:start].strip():
            gaps.append((cursor, start))
        cursor = max(cursor, end)
    return tuple(gaps)


def _validate_manifest_layout(units: list[SourceUnit]) -> None:
    cursor = 0
    for unit in units:
        if unit.absolute_start != cursor:
            raise SourceSpanValidationError(
                "SPLIT_SOURCE_INVALID", "non-contiguous source units"
            )
        cursor += len(unit.raw_text)


def _content_blocks(
    content_list: list[object],
) -> Iterable[tuple[str, int | None, str | None]]:
    for item in content_list:
        values = item if isinstance(item, list) else [item]
        for block in values:
            if not isinstance(block, Mapping):
                continue
            text = next(
                (
                    block[key]
                    for key in ("text", "content", "markdown")
                    if isinstance(block.get(key), str)
                ),
                None,
            )
            if text is None:
                continue
            raw_page = block.get(
                "page_no", block.get("page_idx", block.get("page_index"))
            )
            page = None
            if isinstance(raw_page, int) and not isinstance(raw_page, bool):
                candidate = raw_page if "page_no" in block else raw_page + 1
                if candidate >= 1:
                    page = candidate
            block_id = block.get("id") or block.get("block_id")
            yield (
                text,
                page,
                block_id if isinstance(block_id, str) and block_id else None,
            )


def _local_image_artifacts(
    value: Mapping[str, object],
    *,
    source_artifact_id: str | None,
) -> dict[str, str]:
    # The artifact loader is responsible for authenticating these references.
    # A path or bare ID is not ownership evidence; sandbox text has no owner.
    if source_artifact_id is None:
        return {}
    return {
        path: item["artifact_id"]
        for path, item in value.items()
        if isinstance(path, str)
        and _is_local_image_path(path)
        and isinstance(item, Mapping)
        and isinstance(item.get("artifact_id"), str)
        and item["artifact_id"].strip()
        and item.get("source_artifact_id") == source_artifact_id
    }


def _is_local_image_path(path: str) -> bool:
    decoded = unquote(path)
    try:
        parsed = urlsplit(decoded)
    except ValueError:
        return False
    return bool(
        decoded
        and not decoded.startswith("/")
        and "\\" not in decoded
        and not parsed.scheme
        and not parsed.netloc
        and not parsed.query
        and not parsed.fragment
        and ".." not in PurePosixPath(decoded).parts
        and all(char.isprintable() for char in decoded)
    )


def _image_paths(text: str) -> tuple[str, ...]:
    return tuple(match.group(1).strip("<>") for match in _IMAGE_RE.finditer(text))


def _range_dict(value: ResolvedRange | None) -> dict[str, object] | None:
    if value is None:
        return None
    return {"start": value.start, "end": value.end, "unit_ids": list(value.unit_ids)}
