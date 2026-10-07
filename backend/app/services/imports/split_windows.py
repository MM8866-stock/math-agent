"""Deterministic source windows, source-bound registries and full-paper merge.

Blueprints contain positions only. A window is materialized after its prior
checkpoints have been verified; its exact message hash can never drift on retry.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import json

from app.llm.contracts import ProductionSplitDocument, SharedContext
from app.llm.prompts import build_production_split_system_prompt
from app.services.imports.source_spans import (
    SourceManifest,
    SourceSpanValidationError,
    SplitValidationScope,
    ValidatedSplitSpans,
    _validate_document,
    validate_split_spans,
)
from app.services.imports.split_config import SplitLimits

PLAN_VERSION = "split-window-v1"
WINDOW_INSTRUCTIONS = """Classify only the core range. Other visible units are read-only
context. A question belongs to the core containing its stem's starting offset;
it may end in visible context. Report complete=false when a boundary cannot be
closed. Do not split a question merely at a core boundary. Explain every core
character as a question, shared material, excluded range or unmatched answer.
Use the supplied registered shared-context IDs only when their exact source is
visible. Keep separated answers unmatched; the server associates them after
the whole paper. Respect previously occupied ranges as read-only evidence."""


def canonical_json(value):
    """把值序列化为键有序、无多余空格的规范化 JSON 文本。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def content_hash(value):
    """对规范化 JSON 计算 SHA-256，作为内容摘要。"""
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def measure_input(value: str) -> int:
    # Same conservative UTF-8 units as llm.execution._input_units; no guessed
    # tokenizer ratio can admit more input than the durable reservation.
    """返回文本的 UTF-8 字节长度，作为配额计量单位。"""
    return len(value.encode("utf-8"))


@dataclass(frozen=True)
class SplitWindow:
    """一个切题窗口的核心区间、可见范围与上下文引用。"""
    core_start: int
    core_end: int
    visible_ranges: tuple[tuple[int, int], ...]
    context_ids: tuple[str, ...] = ()
    context_registry_hash: str = ""
    replan_index: int = 0
    supersedes_window_hash: str | None = None
    materialized_window_hash: str | None = None
    message_hash: str | None = None
    messages: list[dict] = field(default_factory=list, repr=False, compare=False)
    registry: dict = field(default_factory=dict, repr=False, compare=False)
    occupied: tuple[tuple[int, int], ...] = field(default=(), repr=False, compare=False)

    def to_state(self):
        """把窗口的可持久化字段导出为字典（不含消息体）。"""
        return {
            key: getattr(self, key)
            for key in (
                "core_start",
                "core_end",
                "visible_ranges",
                "context_ids",
                "context_registry_hash",
                "replan_index",
                "supersedes_window_hash",
                "materialized_window_hash",
                "message_hash",
            )
        }


@dataclass(frozen=True)
class SplitWindowPlan:
    """切题窗口计划：源摘要、配置摘要与全部窗口。"""
    source_sha256: str
    config_hash: str
    windows: tuple[SplitWindow, ...]
    planned_count: int
    plan_version: str = PLAN_VERSION

    def to_state(self):
        """把窗口计划序列化为可保存的字典。"""
        return {
            "plan_version": self.plan_version,
            "source_sha256": self.source_sha256,
            "config_hash": self.config_hash,
            "planned_count": self.planned_count,
            "windows": [window.to_state() for window in self.windows],
        }

    @classmethod
    def from_state(cls, raw):
        """从字典还原窗口计划，校验版本、数量与窗口连续性。"""
        try:
            if raw["plan_version"] != PLAN_VERSION:
                raise ValueError
            items = tuple(
                SplitWindow(
                    **{
                        **w,
                        "visible_ranges": tuple(tuple(r) for r in w["visible_ranges"]),
                        "context_ids": tuple(w["context_ids"]),
                    }
                )
                for w in raw["windows"]
            )
            if not items or not len(items) <= raw["planned_count"] <= 20:
                raise ValueError
            cursor = 0
            for window in items:
                if (
                    window.core_start != cursor
                    or window.core_end <= cursor
                    or window.replan_index not in (0, 1)
                ):
                    raise ValueError
                cursor = window.core_end
            return cls(
                raw["source_sha256"], raw["config_hash"], items, raw["planned_count"]
            )
        except (ValueError, TypeError, KeyError):
            raise SourceSpanValidationError("SPLIT_CHECKPOINT_INVALID") from None


@dataclass(frozen=True)
class WindowResult:
    """单个窗口的切题结果及其校验后的区间集合。"""
    window: SplitWindow
    spans: ValidatedSplitSpans
    checkpoint_artifact_id: str | None = None
    checkpoint_checksum: str | None = None


def _end(unit):
    return unit.absolute_start + len(unit.raw_text)


def _units_in(manifest, ranges):
    return tuple(
        u
        for u in manifest.units
        if any(a < _end(u) and u.absolute_start < b for a, b in ranges)
    )


def _merge_ranges(ranges):
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return tuple(merged)


def _messages(manifest, window, registry, occupied):
    visible = _units_in(manifest, window.visible_ranges)
    return [
        {"role": "system", "content": build_production_split_system_prompt()},
        {"role": "system", "content": WINDOW_INSTRUCTIONS},
        {
            "role": "user",
            "content": canonical_json(
                {
                    "source_unit_version": manifest.unit_version,
                    "core_range": [window.core_start, window.core_end],
                    "visible_ranges": window.visible_ranges,
                    "registered_contexts": {
                        key: value.model_dump() for key, value in registry.items()
                    },
                    "occupied_ranges": occupied,
                    "units": [
                        {
                            "unit_id": u.unit_id,
                            "absolute_start": u.absolute_start,
                            "raw_text": u.raw_text,
                        }
                        for u in visible
                    ],
                }
            ),
        },
    ]


def _message_units(messages, meter):
    return meter(json.dumps(messages, ensure_ascii=False, separators=(",", ":")))


def plan_split_windows(
    manifest: SourceManifest,
    frozen_limits: SplitLimits,
    *,
    config_hash=None,
    meter=measure_input,
):
    """按配额把源单元切分为连续的核心窗口，超出限制时抛错。"""
    limits, units, windows, index = frozen_limits, manifest.units, [], 0
    if not units or not any(u.raw_text.strip() for u in units):
        raise SourceSpanValidationError("SPLIT_EMPTY")
    while index < len(units):
        end, size = index, 0
        while (
            end < len(units) and size + meter(units[end].raw_text) <= limits.core_tokens
        ):
            size += meter(units[end].raw_text)
            end += 1
        if end == index:
            raise SourceSpanValidationError("SPLIT_INPUT_TOO_LARGE")
        while end > index:
            start_pos, end_pos = units[index].absolute_start, _end(units[end - 1])
            left, right, used = index, end, 0
            # Forward context first helps close questions crossing the core end.
            while (
                right < len(units)
                and used + meter(units[right].raw_text) <= limits.context_tokens
            ):
                used += meter(units[right].raw_text)
                right += 1
            while (
                left > 0
                and used + meter(units[left - 1].raw_text) <= limits.context_tokens
            ):
                used += meter(units[left - 1].raw_text)
                left -= 1
            window = SplitWindow(
                start_pos,
                end_pos,
                ((units[left].absolute_start, _end(units[right - 1])),),
            )
            if (
                _message_units(_messages(manifest, window, {}, ()), meter)
                <= limits.input_tokens
            ):
                break
            window = replace(window, visible_ranges=((start_pos, end_pos),))
            if (
                _message_units(_messages(manifest, window, {}, ()), meter)
                <= limits.input_tokens
            ):
                break
            end -= 1
        if end == index:
            raise SourceSpanValidationError("SPLIT_INPUT_TOO_LARGE")
        windows.append(window)
        if len(windows) > limits.max_windows:
            raise SourceSpanValidationError("SPLIT_WINDOW_LIMIT")
        index = end
    return SplitWindowPlan(
        manifest.source_sha256,
        config_hash or content_hash(limits.model_dump()),
        tuple(windows),
        len(windows),
    )


def context_identifier(manifest, start, end):
    """由源摘要与起止偏移生成共享上下文标识。"""
    return content_hash([manifest.source_sha256, start, end])


def _owns(window, start):
    return window.core_start <= start < window.core_end


def _registry_and_occupied(manifest, previous):
    registry, occupied = {}, []
    for result in previous:
        window, spans = result.window, result.spans
        for value in spans.shared_contexts.values():
            if _owns(window, value.start):
                registry[context_identifier(manifest, value.start, value.end)] = (
                    value.source_range
                )
                occupied.append((value.start, value.end))
        for ranges in spans.question_ranges.values():
            if _owns(window, ranges["stem"].start):
                occupied.extend(
                    (r.start, r.end) for r in ranges.values() if r is not None
                )
        occupied.extend(
            (r.start, r.end)
            for r in (*spans.excluded_ranges, *spans.unmatched_answer_ranges)
            if _owns(window, r.start)
        )
    return registry, _merge_ranges(occupied)


def materialize_split_window(
    manifest, plan, index, previous, limits, *, meter=measure_input
):
    """为指定窗口补齐可见范围、上下文注册表与提示消息，返回可发送的窗口。"""
    if manifest.source_sha256 != plan.source_sha256:
        raise SourceSpanValidationError("SPLIT_CHECKPOINT_INVALID")
    blueprint = plan.windows[index]
    registry, occupied = _registry_and_occupied(manifest, previous)
    by_id = {u.unit_id: u for u in manifest.units}
    mandatory = [(blueprint.core_start, blueprint.core_end)]
    for value in registry.values():
        mandatory.append(
            (by_id[value.start_unit_id].absolute_start, _end(by_id[value.end_unit_id]))
        )
    visible = _merge_ranges([*blueprint.visible_ranges, *mandatory])
    window = replace(blueprint, visible_ranges=visible)
    messages = _messages(manifest, window, registry, occupied)
    context_size = sum(
        meter(u.raw_text)
        for u in _units_in(manifest, visible)
        if not _owns(window, u.absolute_start)
    )
    if (
        not window.replan_index and context_size > limits.context_tokens
    ) or _message_units(messages, meter) > limits.input_tokens:
        window = replace(window, visible_ranges=_merge_ranges(mandatory))
        messages = _messages(manifest, window, registry, occupied)
        context_size = sum(
            meter(u.raw_text)
            for u in _units_in(manifest, window.visible_ranges)
            if not _owns(window, u.absolute_start)
        )
    if (
        not window.replan_index and context_size > limits.context_tokens
    ) or _message_units(messages, meter) > limits.input_tokens:
        raise SourceSpanValidationError(
            "SPLIT_INPUT_TOO_LARGE", "required context does not fit"
        )
    registry_hash = content_hash(
        {
            "contexts": {key: value.model_dump() for key, value in registry.items()},
            "occupied": occupied,
        }
    )
    message_hash = content_hash(messages)
    fingerprint = content_hash(
        {
            "source": plan.source_sha256,
            "config": plan.config_hash,
            "plan_version": plan.plan_version,
            "core": [window.core_start, window.core_end],
            "visible": window.visible_ranges,
            "context_registry_hash": registry_hash,
            "replan_index": window.replan_index,
            "message_hash": message_hash,
        }
    )
    if (
        blueprint.materialized_window_hash
        and blueprint.materialized_window_hash != fingerprint
    ):
        raise SourceSpanValidationError(
            "SPLIT_CHECKPOINT_INVALID", "frozen messages changed"
        )
    return replace(
        window,
        messages=messages,
        registry=registry,
        occupied=occupied,
        context_ids=tuple(sorted(registry)),
        context_registry_hash=registry_hash,
        materialized_window_hash=fingerprint,
        message_hash=message_hash,
    )


def validate_split_window(manifest, window, payload, *, previous=()):
    """校验模型在窗口范围内的切题输出，返回窗口结果并做增量收集。"""
    scope = SplitValidationScope(
        window.visible_ranges,
        (window.core_start, window.core_end),
        window.registry,
        window.occupied,
    )
    spans = validate_split_spans(manifest, payload, scope=scope)
    result = WindowResult(window, spans)
    _collect(manifest, (*previous, result), final=False)
    return result


def _question_signature(spans, question):
    ranges = spans.question_ranges[question.id]
    return (
        tuple(
            (name, value.start, value.end) for name, value in ranges.items() if value
        ),
        tuple(
            sorted(
                (spans.shared_contexts[key].start, spans.shared_contexts[key].end)
                for key in question.shared_context_ids
            )
        ),
    )


def _collect(manifest, results, *, final):
    questions, reports, contexts, excluded, answers = {}, {}, {}, {}, {}
    physical = {}

    def add_range(value, kind, signature):
        key = (value.start, value.end)
        identity = (kind, signature)
        if key in physical and physical[key] != identity:
            raise SourceSpanValidationError("SPLIT_BOUNDARY_CONFLICT")
        for (a, b), _identity in physical.items():
            if (a, b) != key and a < value.end and value.start < b:
                raise SourceSpanValidationError("SPLIT_BOUNDARY_CONFLICT")
        physical[key] = identity

    for result in results:
        window, spans = result.window, result.spans
        for question in spans.document.questions:
            ranges = spans.question_ranges[question.id]
            stem = ranges["stem"]
            signature = _question_signature(spans, question)
            if stem.start in reports and reports[stem.start] != signature:
                raise SourceSpanValidationError("SPLIT_BOUNDARY_CONFLICT")
            reports[stem.start] = signature
            for name, value in ranges.items():
                if value:
                    add_range(value, "question", (stem.start, name))
            if _owns(window, stem.start):
                if stem.start in questions:
                    raise SourceSpanValidationError("SPLIT_BOUNDARY_CONFLICT")
                questions[stem.start] = question.model_copy(
                    update={
                        "id": f"q{stem.start}",
                        "shared_context_ids": [
                            context_identifier(
                                manifest,
                                spans.shared_contexts[key].start,
                                spans.shared_contexts[key].end,
                            )
                            for key in question.shared_context_ids
                        ],
                    }
                )
        for value in spans.shared_contexts.values():
            key = context_identifier(manifest, value.start, value.end)
            add_range(value, "shared", key)
            if _owns(window, value.start):
                contexts[key] = SharedContext(id=key, range=value.source_range)
        for entry, value in zip(
            spans.document.excluded_ranges, spans.excluded_ranges, strict=True
        ):
            add_range(value, "excluded", entry.reason)
            if _owns(window, value.start):
                excluded[(value.start, value.end)] = entry
        for entry, value in zip(
            spans.document.unmatched_answer_ranges,
            spans.unmatched_answer_ranges,
            strict=True,
        ):
            add_range(value, "answer", None)
            if _owns(window, value.start):
                answers[(value.start, value.end)] = entry
    if final and set(reports) != set(questions):
        raise SourceSpanValidationError(
            "SPLIT_BOUNDARY_CONFLICT", "missing source owner"
        )
    # Per-window wire Schema was already checked. Aggregate may contain up to
    # 500 questions; do not reapply the wire-only limit of 100 to a whole paper.
    return ProductionSplitDocument.model_construct(
        schema_version="production-split-v1",
        questions=[questions[key] for key in sorted(questions)],
        shared_contexts=list(contexts.values()),
        excluded_ranges=list(excluded.values()),
        unmatched_answer_ranges=list(answers.values()),
    )


def merge_split_windows(manifest, plan, results, limits):
    """合并各窗口结果为一篇切题文档，校验窗口顺序与题数限制。"""
    if len(results) != len(plan.windows):
        raise SourceSpanValidationError("SPLIT_CHECKPOINT_INVALID")
    for window, result in zip(plan.windows, results, strict=True):
        if (window.core_start, window.core_end, window.replan_index) != (
            result.window.core_start,
            result.window.core_end,
            result.window.replan_index,
        ):
            raise SourceSpanValidationError("SPLIT_CHECKPOINT_INVALID")
    document = _collect(manifest, results, final=True)
    if not document.questions:
        raise SourceSpanValidationError("SPLIT_EMPTY")
    if len(document.questions) > limits.max_questions:
        raise SourceSpanValidationError("SPLIT_QUESTION_LIMIT")
    return _validate_document(manifest, document)


def replan_split_window(manifest, plan, index, limits, *, meter=measure_input):
    """边界未定时重切指定窗口并插入后继窗口，返回更新后的计划。"""
    old = plan.windows[index]
    if old.replan_index >= limits.boundary_replans:
        raise SourceSpanValidationError("SPLIT_BOUNDARY_UNRESOLVED")
    if plan.planned_count >= limits.max_windows:
        raise SourceSpanValidationError("SPLIT_WINDOW_LIMIT")
    # The core partition is preserved. Drop unrelated backward context and
    # expand forward within the full serialized-input budget, exactly once.
    window = replace(
        old,
        replan_index=old.replan_index + 1,
        supersedes_window_hash=old.materialized_window_hash,
        materialized_window_hash=None,
        message_hash=None,
        messages=[],
    )
    right = old.core_end
    for unit in manifest.units:
        if unit.absolute_start < old.core_end:
            continue
        candidate = replace(window, visible_ranges=((old.core_start, _end(unit)),))
        if (
            _message_units(
                _messages(manifest, candidate, old.registry, old.occupied), meter
            )
            > limits.input_tokens
        ):
            break
        right = _end(unit)
    if right <= max(end for _start, end in old.visible_ranges):
        raise SourceSpanValidationError("SPLIT_BOUNDARY_UNRESOLVED")
    window = replace(window, visible_ranges=((old.core_start, right),))
    # Serial execution has no validated successor. Clear any later frozen
    # blueprint so changed ownership/context will produce a fresh hash.
    successors = tuple(
        replace(w, materialized_window_hash=None, message_hash=None, messages=[])
        for w in plan.windows[index + 1 :]
    )
    return replace(
        plan,
        windows=(*plan.windows[:index], window, *successors),
        planned_count=plan.planned_count + 1,
    )
