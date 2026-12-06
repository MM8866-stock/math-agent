"""定位文本绑定：只验证原文覆盖和身份，不推断题干/选项的语义归属。"""
from __future__ import annotations

import re

LABEL_SCHEMA_VERSION_V6 = "question-block-labels-v6"
LABEL_CONTRACT_SOURCE_COMPLETE = "source-complete-v1"


def label_contract_supported(schema: str, version: object) -> bool:
    """缺省是冻结旧契约，非空版本必须精确匹配其线协议；不能静默升级。"""
    return version is None or (schema == LABEL_SCHEMA_VERSION_V6 and version == LABEL_CONTRACT_SOURCE_COMPLETE)

TEXT_SEMANTICS_VERSION = "llm-text-bindings-v1"
TEXT_FIELDS = {"stem", "option", "answer", "solution", "notes", "unknown"}
TEXT_KEYS = {"text_segments"}


def binding_text(block: dict) -> str:
    """与复用层相同的数学/换行表示；不把图片路径转写为文字。"""
    if "binding_text" in block:
        return block["binding_text"]
    spans = block.get("content_spans")
    if not spans:
        return str(block.get("text") or "")
    chunks, previous_line = [], None
    for span in spans:
        kind = span.get("type")
        if span.get("image_path") and kind not in {"inline_equation", "interline_equation"}:
            # 混有内嵌图片的文字块不能假装已有完整文字来源。
            return ""
        text = span.get("html") if kind == "table" else span.get("content")
        if not isinstance(text, str):
            return ""
        if kind in {"inline_equation", "interline_equation"}:
            delimiter = "$$" if kind == "interline_equation" else "$"
            text = delimiter + text + delimiter
        locator = span.get("source_locator") or ""
        line = locator.rsplit(".spans[", 1)[0]
        if chunks and line != previous_line:
            chunks.append("\n")
        elif chunks and chunks[-1].endswith("$") and text.startswith("$"):
            chunks.append(" ")
        chunks.append(text)
        previous_line = line
    return "".join(chunks)


_ANSWER_PREFIXES = frozenset({"【答案】", "【参考答案】", "答案：", "答案:", "答：", "答:"})
_SOLUTION_PREFIXES = frozenset({
    "【解析】", "【解答】", "【详解】", "【分析】", "【证明】",
    "解析：", "解析:", "解答：", "解答:", "解：", "解:",
})
_SHORTHAND_OPTIONAL_KEYS = frozenset({"option_label", "source_prefix", "notes_role"})


class SegmentValidationError(ValueError):
    """带安全固定错误码的片段校验异常，供诊断与模型纠错透传具体原因。"""

    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)


def expand_text_binding(text: str, binding: object) -> tuple[bool, object, str | None]:
    """解析单条 text_bindings：兼容完整 segments 与单字段整块简写。

    返回 (ok, segments_or_none, error_message)。整块简写会在校验层确定性展开为
    完整原文 segment，不改变落盘格式与下游消费契约。
    """
    if not isinstance(binding, dict) or not isinstance(binding.get("block_id"), str):
        return False, None, "文字绑定包含非法字段"
    keys = set(binding)
    if keys == {"block_id", "segments"}:
        return True, binding["segments"], None
    if "field" in keys and "segments" not in keys and keys <= {"block_id", "field", *_SHORTHAND_OPTIONAL_KEYS}:
        if not text.strip():
            # 交给上层 source_complete 空来源检查给出统一提示。
            return True, [{"field": binding["field"], "source_text": text}], None
        segment: dict[str, object] = {"field": binding["field"], "source_text": text}
        for extra in _SHORTHAND_OPTIONAL_KEYS:
            if extra in binding and binding[extra] is not None:
                segment[extra] = binding[extra]
        return True, [segment], None
    return False, None, "文字绑定包含非法字段"


def segment_ranges(text: str, segments: object) -> list[tuple[dict, int, int]]:
    """按原文顺序精确覆盖；只允许段间空白，不靠模糊匹配或标点猜边界。"""
    if not isinstance(segments, list) or not segments:
        raise SegmentValidationError("empty_segments", "文字绑定必须有非空片段清单")
    cursor, result = 0, []
    for segment in segments:
        if not isinstance(segment, dict) or set(segment) - {"field", "source_text", "option_label", "source_prefix", "notes_role"}:
            raise SegmentValidationError("invalid_segment_fields", "文字绑定包含非法字段")
        field, source = segment.get("field"), segment.get("source_text")
        if not isinstance(field, str) or field not in TEXT_FIELDS:
            raise SegmentValidationError("invalid_field", "文字字段仅允许 stem/option/answer/solution/notes/unknown")
        if not isinstance(source, str) or not source.strip():
            raise SegmentValidationError("empty_source_text", "文字片段原文不能为空")
        if field == "option":
            if segment.get("option_label") not in tuple("ABCDEFGH"):
                raise SegmentValidationError("option_label_invalid", "文字选项必须带单个 A-H 标签")
        elif "option_label" in segment:
            raise SegmentValidationError("option_label_forbidden", "非选项文字禁止携带选项标签")
        if field == "notes":
            if segment.get("notes_role") not in ("stem", "solution"):
                raise SegmentValidationError("notes_role_missing", "备注必须明确题面或解析归属")
        elif "notes_role" in segment:
            raise SegmentValidationError("notes_role_forbidden", "非备注文字禁止携带备注归属")
        prefix = segment.get("source_prefix", "")
        if not isinstance(prefix, str) or not source.startswith(prefix) or field == "unknown" and prefix:
            raise SegmentValidationError("source_prefix_mismatch", "原文前缀必须是片段的精确开头")
        if prefix:
            label = segment.get("option_label")
            allowed = (field == "option" and re.fullmatch(
                rf"\s*(?:{label}[.．、:：)）]|[（(]{label}[)）])\s*", prefix
            )) or (field == "answer" and prefix.strip() in _ANSWER_PREFIXES) or (
                field == "solution" and prefix.strip() in _SOLUTION_PREFIXES
            )
            if not allowed:
                raise SegmentValidationError("source_prefix_invalid", "原文前缀只能是显式选项标签或答案解析标题")
        start = text.find(source, cursor)
        if start < 0 or text[cursor:start].strip():
            raise SegmentValidationError("source_text_mismatch", "文字绑定改写、重复、乱序或遗漏原文")
        end = start + len(source)
        result.append((segment, start, end))
        cursor = end
    if text[cursor:].strip():
        raise SegmentValidationError("source_text_incomplete", "文字绑定未覆盖全部原文")
    return result


def invalidate_text_binding(label: dict, previous: dict, *, role_changed: bool = False) -> None:
    """人工改变归属/角色后不能沿用模型旧语义；不按新粗角色猜填。"""
    if "text_segments" in previous and label.get("label_schema_version") == LABEL_SCHEMA_VERSION_V6 and (
        role_changed or any(label.get(k) != previous.get(k) for k in ("owner_type", "owner_key", "role"))
    ):
        label["text_segments"] = None
