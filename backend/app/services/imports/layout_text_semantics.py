"""定位文本绑定：只验证原文覆盖和身份，不推断题干/选项的语义归属。"""
from __future__ import annotations

import re

from app.services.imports.option_prefixes import OPTION_MARKER_PATTERN

LABEL_SCHEMA_VERSION_V6 = "question-block-labels-v6"
LABEL_CONTRACT_SOURCE_COMPLETE_V1 = "source-complete-v1"
LABEL_CONTRACT_SOURCE_COMPLETE_V2 = "source-complete-v2"
LABEL_CONTRACT_SOURCE_COMPLETE = "source-complete-v3"
NOTES_CONTRACTS = (LABEL_CONTRACT_SOURCE_COMPLETE_V2, LABEL_CONTRACT_SOURCE_COMPLETE)


def label_contract_supported(schema: str, version: object) -> bool:
    """缺省是冻结旧契约，非空版本必须精确匹配其线协议；不能静默升级。"""
    return version is None or (
        schema == LABEL_SCHEMA_VERSION_V6
        and version in (LABEL_CONTRACT_SOURCE_COMPLETE_V1, *NOTES_CONTRACTS)
    )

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
_NOTES_HEADINGS = ("【标注】", "【备注】")
PROTECTED_MARKDOWN = re.compile(
    r"<table\b[^>]*>.*?</table\s*>|\$\$.*?\$\$|(?<!\\)\$.*?(?<!\\)\$|"
    r"\\\(.*?\\\)|\\\[.*?\\\]|`{3}.*?`{3}|!\[[^\]]*\]\([^)]+\)", re.S | re.I,
)
_SECTION_HEADINGS = (*_NOTES_HEADINGS, *sorted(
    prefix for prefix in _ANSWER_PREFIXES | _SOLUTION_PREFIXES if prefix.startswith("【")
))
_HEADING_OR_PROTECTED = re.compile(
    PROTECTED_MARKDOWN.pattern + "|(" + "|".join(map(re.escape, _SECTION_HEADINGS)) + ")", PROTECTED_MARKDOWN.flags,
)
_NOTES_HEADING_ERROR = "题内【标注】或【备注】标题及同一行注释须绑定到 notes，并注明 notes_role"


def source_prefix_instruction() -> str:
    """与 segment_ranges 共用允许的标题，不把提示词外的标题误当可剥离前缀。"""
    return (
        "source_prefix 白名单：option 仅限本选项标签；"
        f"answer 仅限{'、'.join(sorted(_ANSWER_PREFIXES))}；"
        f"solution 仅限{'、'.join(sorted(_SOLUTION_PREFIXES))}。"
        "stem、notes、unknown 永远省略 source_prefix；其他小标题连同原文保留，不得自行造前缀。"
        "source_prefix 只是精确标记，绝不能从 source_text 删掉它。独立标题也是非空原文，"
        '如整块仅有【解析】，写 {"block_id":"…","field":"solution","source_prefix":"【解析】"}。'
        "同块兼有题面、答案、解析时必须拆 segments，逐段原样照录，不能合并到题干。"
    )


def notes_binding_instruction(contract: str | None) -> str:
    if contract not in NOTES_CONTRACTS:
        return ""
    headings = "、".join(_NOTES_HEADINGS)
    return (
        f"题内以{headings}为标题的片段是该题的 notes，包括标题后紧跟【知识点】等子标签的情况。"
        "归入所属题目，保留原文标题并明确 field=notes，不得用 unknown 或当成题干、答案、解析。"
        "同一块混有其他字段时逐段切分，不能把显式答案或解析标题及正文并入 notes。"
        "多段标注或备注都要保留；跨块的注释子项若有原文依据，逐块绑定，不按邻接猜测。"
        "根据原文说明备注附属于题面还是解答，分别填写 notes_role=stem 或 solution；"
        "答案区、解析区内的题内标注使用 solution。粗块角色禁止写 notes；"
        "不要因有标注就创建答案或解析区，独立备注可归 question_body。"
        "题外教学备注按结构块处理；题干正文或公式中引用上述字样时保持原字段。"
        "收到 notes_heading_requires_notes 时，核对原文边界、备注字段和 notes_role 后修正绑定。"
    )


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


def segment_ranges(text: str, segments: object, *, require_notes_headings: bool = False) -> list[tuple[dict, int, int]]:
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
            marker = re.fullmatch(OPTION_MARKER_PATTERN, prefix.strip())
            allowed = (
                (field == "option" and marker and (marker[1] or marker[2]) == label)
                or (field == "answer" and prefix.strip() in _ANSWER_PREFIXES)
                or (field == "solution" and prefix.strip() in _SOLUTION_PREFIXES)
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
    if require_notes_headings:
        _validate_notes_headings(text, result)
    return result


def _validate_notes_headings(text: str, ranges: list[tuple[dict, int, int]]) -> None:
    """校验题内显式标题及同一行注释，其他语义由模型声明。"""

    headings = (match for match in _HEADING_OR_PROTECTED.finditer(text) if match[1] is not None)
    heading = next(headings, None)
    notes_line_end = 0
    notes_role = None
    for segment, start, end in ranges:
        field = segment["field"]
        if (start < notes_line_end and field == "notes" and segment["notes_role"] != notes_role
                and not segment["source_text"].lstrip().startswith(_NOTES_HEADINGS)):
            raise SegmentValidationError("notes_heading_requires_notes", _NOTES_HEADING_ERROR)
        if start < notes_line_end and field != "notes":
            source = segment["source_text"].lstrip()
            # 行内的已验证选项标签或答案解析标题可开始新的字段。
            if not (
                segment.get("source_prefix")
                or field == "answer" and source.startswith(tuple(_ANSWER_PREFIXES))
                or field == "solution" and source.startswith(tuple(_SOLUTION_PREFIXES))
            ):
                raise SegmentValidationError("notes_heading_requires_notes", _NOTES_HEADING_ERROR)
            notes_line_end = 0
        while heading is not None and heading.start() < end:
            line_start = max(start, text.rfind("\n", start, heading.start()) + 1)
            if not text[line_start:heading.start()].strip():
                if heading[1] in _NOTES_HEADINGS:
                    if field != "notes" or heading.end() > end:
                        raise SegmentValidationError("notes_heading_requires_notes", _NOTES_HEADING_ERROR)
                    newline = text.find("\n", heading.end())
                    notes_line_end = newline if newline != -1 else len(text)
                    notes_role = segment["notes_role"]
                elif field == "notes":
                    raise SegmentValidationError("notes_contains_field_heading", "备注不能吞并独立的答案或解析标题")
            heading = next(headings, None)


def invalidate_text_binding(label: dict, previous: dict, *, role_changed: bool = False) -> None:
    """人工改变归属/角色后不能沿用模型旧语义；不按新粗角色猜填。"""
    if "text_segments" in previous and label.get("label_schema_version") == LABEL_SCHEMA_VERSION_V6 and (
        role_changed or any(label.get(k) != previous.get(k) for k in ("owner_type", "owner_key", "role"))
    ):
        label["text_segments"] = None


def _literal_binding(text, binding):
    """只拒绝无效的可选剥离请求；原文字段、段界和选项身份必须已明确。"""
    ok, segments, _ = expand_text_binding(text, binding)
    if not ok or not isinstance(segments, list):
        return None
    changed = False
    repaired = []
    for part in segments:
        if not isinstance(part, dict) or not isinstance(part.get("source_text"), str):
            return None
        item = dict(part)
        repaired.append(item)
        prefix = item.get("source_prefix")
        if not isinstance(prefix, str) or not prefix:
            continue
        source = item["source_text"]
        field = item.get("field")
        try:
            segment_ranges(source, [item])
        except SegmentValidationError as exc:
            if exc.code not in ("source_prefix_invalid", "source_prefix_mismatch"):
                return None
            if field in ("stem", "answer", "solution", "notes"):
                del item["source_prefix"]
            elif field == "option":
                proposed = re.fullmatch(OPTION_MARKER_PATTERN, prefix.strip())
                actual = re.match(r"\s*" + OPTION_MARKER_PATTERN, source)
                if not all(m and (m[1] or m[2]) == item.get("option_label") for m in (proposed, actual)):
                    return None
                item["source_prefix"] = actual[0]
            else:
                return None
            changed = True
    if not changed:
        return None
    try:
        segment_ranges(text, repaired, require_notes_headings=True)
    except SegmentValidationError:
        return None
    return {"block_id": binding["block_id"], "segments": repaired}


def retain_literal_prefixes(payload, blocks, observation):
    """V3 仅在模型原文完全可验证时保留标题，响应摘要仍指向入站原件。"""
    if not isinstance(payload, dict) or not isinstance(payload.get("questions"), list):
        return
    by_id = {b["id"]: b for b in blocks}
    changed = []
    for q in payload["questions"]:
        if not isinstance(q, dict) or not isinstance(q.get("text_bindings"), list):
            continue
        for index, binding in enumerate(q["text_bindings"]):
            bid = binding.get("block_id") if isinstance(binding, dict) else None
            if not isinstance(bid, str) or bid not in by_id:
                continue
            repaired = _literal_binding(binding_text(by_id[bid]), binding)
            if repaired is not None:
                q["text_bindings"][index] = repaired
                changed.append(bid)
    if changed:
        observation["source_prefix_repairs"] = {"count": len(changed), "block_ids": changed[:12]}
