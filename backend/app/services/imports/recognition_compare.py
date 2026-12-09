"""严格比较契约：模型只定位差异，不能裁决或替换原题。

只统一换行编码；不压缩空白，不剥离公式分隔符，不合并 Unicode 数学字符。
原文位置采用 Python 字符偏移，所有引用均由程序重新验证。
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

FIELDS = ("stem_markdown", "options", "answer", "solution")


class ComparisonInvalid(ValueError):
    """不完整或越权的比较响应。"""


def normalized_fields(value: object) -> dict:
    if not isinstance(value, dict):
        raise ComparisonInvalid("question must be an object")
    fields = {}
    for key in FIELDS:
        item = value.get(key)
        if key == "options":
            if not isinstance(item, list) or any(
                not isinstance(option, dict) or set(option) != {"label", "text"}
                or not all(isinstance(v, str) for v in option.values())
                for option in item
            ):
                raise ComparisonInvalid("invalid options")
            fields[key] = [{k: v.replace("\r\n", "\n").replace("\r", "\n") for k, v in o.items()} for o in item]
        else:
            if not isinstance(item, str):
                raise ComparisonInvalid("missing text field")
            fields[key] = item.replace("\r\n", "\n").replace("\r", "\n")
    if not fields["stem_markdown"].strip():
        raise ComparisonInvalid("empty stem")
    return fields


def field_text(value: dict, field: str) -> str:
    item = value[field]
    return json.dumps(item, ensure_ascii=False, separators=(",", ":")) if field == "options" else item


def compare_exact(a: object, b: object) -> dict:
    """生成完整、稳定、可回指的保守冲突集。解析失败永远不是一致。"""
    try:
        left, right = normalized_fields(a), normalized_fields(b)
    except ComparisonInvalid:
        return {"status": "incomplete", "conflicts": [], "error": "invalid_or_empty_question"}
    return _compare_normalized(left, right)


def _compare_normalized(left: dict, right: dict) -> dict:
    conflicts = []
    for field in FIELDS:
        if left[field] == right[field]:
            continue
        av, bv = field_text(left, field), field_text(right, field)
        identity = hashlib.sha256(json.dumps([field, av, bv], ensure_ascii=False).encode()).hexdigest()[:24]
        conflicts.append({"id": identity, "field": field,
                          "a": {"text": av, "start": 0, "end": len(av)},
                          "b": {"text": bv, "start": 0, "end": len(bv)}})
    return {"status": "conflicted" if conflicts else "agreed", "conflicts": conflicts, "error": None}


def validate_comparison(raw: object, a: object, b: object) -> dict:
    """拒绝新增题目字段、裁决、丢失差异及无法回指输入的引用。"""
    try:
        left, right = normalized_fields(a), normalized_fields(b)
    except ComparisonInvalid:
        raise ComparisonInvalid("incomplete inputs") from None
    baseline = _compare_normalized(left, right)
    if not isinstance(raw, dict) or set(raw) != {"conflicts"} or not isinstance(raw["conflicts"], list):
        raise ComparisonInvalid("unexpected comparison schema")
    covered = set()
    conflicts = []
    for item in raw["conflicts"]:
        if not isinstance(item, dict) or set(item) != {"field", "a", "b"} or item["field"] not in FIELDS:
            raise ComparisonInvalid("invalid conflict")
        field = item["field"]
        for side, source in (("a", left), ("b", right)):
            ref = item[side]
            if not isinstance(ref, dict) or set(ref) != {"text", "start", "end"}:
                raise ComparisonInvalid("invalid reference")
            start, end = ref["start"], ref["end"]
            text = field_text(source, field)
            if type(start) is not int or type(end) is not int or not 0 <= start <= end <= len(text) or text[start:end] != ref["text"]:
                raise ComparisonInvalid("reference does not match input")
        if item["a"]["text"] == item["b"]["text"]:
            raise ComparisonInvalid("conflict has equal text")
        covered.add(field)
        identity = hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        conflicts.append({"id": identity, **deepcopy(item)})
    expected = {item["field"] for item in baseline["conflicts"]}
    if covered != expected:
        raise ComparisonInvalid("comparison omitted or invented a changed field")
    # 模型可能只定位同一字段中的部分差异。始终保留确定性的整字段双方原文，
    # 不能用一个已定位片段掩盖同字段其他数字、公式或符号变化。
    for conflict in baseline["conflicts"]:
        conflict["locations"] = [deepcopy(item) for item in conflicts if item["field"] == conflict["field"]]
    return baseline


def validate_recheck(raw: object, comparison: dict, *, student: bool) -> dict:
    """复核建议与逐冲突说明分离；未解决项显式保留，不意味着批准。"""
    if not isinstance(raw, dict) or set(raw) != {"suggestion", "explanations", "unresolved"}:
        raise ComparisonInvalid("unexpected recheck schema")
    if not isinstance(raw['suggestion'], dict) or set(raw['suggestion']) != set(FIELDS):
        raise ComparisonInvalid('unexpected suggestion fields')
    suggestion = normalized_fields(raw["suggestion"])
    ids = {item["id"] for item in comparison["conflicts"]}
    explanations, unresolved = raw["explanations"], raw["unresolved"]
    if (not isinstance(explanations, dict) or set(explanations) != ids
            or not all(isinstance(v, str) and v.strip() for v in explanations.values())
            or not isinstance(unresolved, list) or any(not isinstance(v, str) or v not in ids for v in unresolved)
            or len(set(unresolved)) != len(unresolved)):
        raise ComparisonInvalid("invalid conflict explanations")
    if student:
        suggestion["answer"] = ""
        suggestion["solution"] = ""
    return {"status": "uncertain" if unresolved else "succeeded", "suggestion": suggestion,
            "explanations": deepcopy(explanations), "unresolved": list(unresolved)}
