"""HTTP 响应的独立断言与精确比较；返回的业务值必须经安全投影再输出。"""

import hashlib
import json
import re
import uuid
from datetime import datetime, timezone
from decimal import Decimal, localcontext

from .format import (
    _JSON_PATH, _SCHEMA, _check_headers, _parse_decimal,
    canonical_bytes, loads_strict, validate_schema,
)
from .model import HttpResponse, Issue, ToolError


_MISSING = object()
_RULE_GROUPS = ("ignore_paths", "allow_extra_paths", "time_paths", "numeric_tolerances")


def _tokens(path: str) -> tuple:
    if not isinstance(path, str) or not re.fullmatch(_JSON_PATH, path):
        raise ToolError("INVALID_JSON_PATH")
    tokens = []
    for field, index in re.findall(r"\.([A-Za-z_][A-Za-z0-9_-]*)|\[([0-9]+|\*)\]", path[1:]):
        try:
            tokens.append(field if field else "*" if index == "*" else int(index))
        except ValueError:
            raise ToolError("INVALID_JSON_PATH") from None
    return tuple(tokens)


def _child(path: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{path}[{key}]"
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]*", key):
        return f"{path}.{key}"
    return f"{path}[{json.dumps(key, ensure_ascii=False)}]"


def select_path(value: object, path: str) -> list[tuple[str, object]]:
    """仅支持根、字段、非负索引和数组通配；返回具体路径，缺失不等于 null。"""
    selected = [("$", value)]
    for token in _tokens(path):
        following = []
        for concrete, item in selected:
            if token == "*" and isinstance(item, list):
                following.extend((_child(concrete, n), child) for n, child in enumerate(item))
            elif isinstance(token, int) and isinstance(item, list) and token < len(item):
                following.append((_child(concrete, token), item[token]))
            elif isinstance(token, str) and token != "*" and isinstance(item, dict) and token in item:
                following.append((_child(concrete, token), item[token]))
        selected = following
    return selected


def _kind(value: object) -> str:
    if value is None:
        return "null"
    if type(value) is bool:
        return "boolean"
    if type(value) is int or isinstance(value, Decimal) and value.is_finite():
        return "number"
    if type(value) is str:
        return "string"
    if type(value) is list:
        return "array"
    if type(value) is dict:
        return "object"
    raise ToolError("INVALID_COMPARISON_VALUE")


def _matches(pattern: tuple, concrete: tuple) -> bool:
    return len(pattern) == len(concrete) and all(
        (isinstance(b, int) if a == "*" else a == b) for a, b in zip(pattern, concrete)
    )


def _projection(value: object) -> object:
    return {"missing": True} if value is _MISSING else value


def _diff(left: object, right: object, path: str, *, tokens: tuple = (),
          compiled: dict | None = None, target: str = "", ignored: bool = False) -> list[Issue]:
    compiled = compiled or {}

    def matched(group: str) -> dict | None:
        return next((entry for pattern, entry in compiled.get(group, []) if _matches(pattern, tokens)), None)

    if left is _MISSING or right is _MISSING:
        extra = matched("allow_extra_paths")
        if (left is _MISSING and tokens and isinstance(tokens[-1], str)
                and extra and extra["side"] in (target, "both")):
            return []
        code = "FIELD_EXTRA" if left is _MISSING else "FIELD_MISSING"
        return [Issue(code, path, _projection(left), _projection(right))]
    kind = _kind(left)
    if kind != _kind(right):
        return [Issue("TYPE_MISMATCH", path, left, right)]
    ignored = ignored or matched("ignore_paths") is not None
    if matched("time_paths"):
        equal = _timestamp(left) == _timestamp(right)
        return [] if equal else [Issue("VALUE_MISMATCH", path, left, right)]
    tolerance = matched("numeric_tolerances")
    if tolerance:
        if kind != "number":
            raise ToolError("INVALID_RULE_VALUE")
        with localcontext() as context:
            context.prec = 512
            equal = abs(Decimal(left) - Decimal(right)) <= Decimal(tolerance["absolute"])
        return [] if equal else [Issue("VALUE_MISMATCH", path, left, right)]
    issues = []
    if kind == "object":
        for key in sorted(left.keys() | right.keys()):
            issues.extend(_diff(left.get(key, _MISSING), right.get(key, _MISSING), _child(path, key),
                                tokens=(*tokens, key), compiled=compiled, target=target, ignored=ignored))
    elif kind == "array":
        if len(left) != len(right):
            issues.append(Issue("ARRAY_LENGTH", path, len(left), len(right)))
        for index, (a, b) in enumerate(zip(left, right)):
            issues.extend(_diff(a, b, _child(path, index), tokens=(*tokens, index),
                                compiled=compiled, target=target, ignored=ignored))
    elif not ignored and left != right:
        issues.append(Issue("VALUE_MISMATCH", path, left, right))
    return issues


def compare_snapshot(expected: dict, actual: dict, rules: dict, target: str) -> list[Issue]:
    """返回全部差异；显示条数限制属于调用方，不影响失败判定。"""
    compiled = _rules(rules)
    if target not in ("python", "java"):
        raise ToolError("INVALID_TARGET")
    _validate_snapshot(expected, rules["mode"])
    _validate_snapshot(actual, rules["mode"])
    issues = _diff(expected["status"], actual["status"], "$.status")
    left_headers, right_headers = _headers(expected["headers"]), _headers(actual["headers"])
    for name in sorted(name.lower() for name in rules["header_names"]):
        path = _child("$.headers", name)
        left, right = left_headers.get(name, _MISSING), right_headers.get(name, _MISSING)
        if left is _MISSING and right is _MISSING:
            issues.append(Issue("FIELD_MISSING", path, {"required": True}, {"missing": True}))
        else:
            issues.extend(_diff(left, right, path))
    left, right = expected["body"]["value"], actual["body"]["value"]
    issues.extend(_diff(left, right, "$.body.value", compiled=compiled, target=target))
    for group in _RULE_GROUPS:
        for entry in rules.get(group, []):
            if not select_path(left, entry["path"]) and not select_path(right, entry["path"]):
                issues.append(Issue("RULE_NO_MATCH", entry["path"], {"rule": group, "minimum_matches": 1}, 0))
    return issues


def _validate_config(value: dict, definition: str) -> None:
    canonical_bytes(value)
    validate_schema(value, {"$defs": _SCHEMA["$defs"], "$ref": f"#/$defs/{definition}"})


def _headers(value: dict) -> dict:
    if type(value) is not dict or any(type(k) is not str or type(v) is not str for k, v in value.items()):
        raise ToolError("INVALID_HEADER")
    _check_headers(value)
    return {key.lower(): item for key, item in value.items()}


def _rules(value: dict) -> dict:
    _validate_config(value, "compare")
    headers = value["header_names"]
    if len({name.lower() for name in headers}) != len(headers):
        raise ToolError("DUPLICATE_HEADER")
    _headers(dict.fromkeys(headers, ""))
    if "content-type" not in {name.lower() for name in headers}:
        raise ToolError("MISSING_CONTENT_TYPE_RULE")
    compiled, seen = {}, []
    for group in (*_RULE_GROUPS, "alias_paths"):
        compiled[group] = []
        for entry in value.get(group, []):
            if value["mode"] != "json":
                raise ToolError("INVALID_COMPARISON_RULE")
            pattern = _tokens(entry["path"])
            # 相同、通配交集和祖先覆盖都拒绝，避免规则优先级悄悄豁免差异。
            for previous in seen:
                if all(a == b or a == "*" and isinstance(b, int) or b == "*" and isinstance(a, int)
                       for a, b in zip(pattern, previous)):
                    raise ToolError("CONFLICTING_RULES")
            seen.append(pattern)
            if group == "numeric_tolerances":
                _parse_decimal(entry["absolute"])
            compiled[group].append((pattern, entry))
    if value.get("alias_paths"):
        raise ToolError("ALIAS_NOT_APPLIED")
    return compiled


def _validate_snapshot(value: dict, mode: str) -> None:
    if (type(value) is not dict or not {"status", "headers", "body"} <= value.keys()
            or value.keys() - {"status", "headers", "body", "rule_hits"}
            or type(value["status"]) is not int or not 100 <= value["status"] <= 599):
        raise ToolError("INVALID_SNAPSHOT")
    _headers(value["headers"])
    body = value["body"]
    if type(body) is not dict or body.keys() != {"kind", "value"} or body["kind"] != mode:
        raise ToolError("INVALID_SNAPSHOT")
    item = body["value"]
    canonical_bytes(item)
    if mode == "text" and type(item) is not str or mode == "status_only" and item is not None:
        raise ToolError("INVALID_SNAPSHOT")
    if mode == "bytes" and (type(item) is not dict or item.keys() != {"sha256", "length"}
            or type(item["length"]) is not int or item["length"] < 0
            or type(item["sha256"]) is not str or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])):
        raise ToolError("INVALID_SNAPSHOT")


def _timestamp(value: object) -> datetime:
    if type(value) is not str or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]{1,6})?(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])", value
    ):
        raise ToolError("INVALID_TIMESTAMP")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ToolError("INVALID_TIMESTAMP") from None


def _assertion_matches(item: object, operation: str, wanted: object) -> bool:
    kind = _kind(item)
    if operation in ("eq", "eq_var"):
        return not _diff(wanted, item, "$")
    if operation == "type":
        return kind == wanted or wanted == "integer" and kind == "number" and item == int(item)
    if operation == "length":
        return kind in ("string", "array", "object") and len(item) == wanted
    if operation == "uuid":
        if kind != "string" or not re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", item):
            return False
        try:
            uuid.UUID(item)
            return True
        except ValueError:
            return False
    if operation == "iso8601":
        try:
            _timestamp(item)
            return True
        except ToolError:
            return False
    raise ToolError("INVALID_ASSERTION")


def check_expect(response: HttpResponse, expect: dict, variables: dict) -> list[Issue]:
    """独立业务断言：不接受比较规则，不因 ignore 或 status_only 跳过。"""
    _validate_config(expect, "expect")
    headers, expected_headers = _headers(response.headers), _headers(expect.get("headers", {}))
    issues = []

    def check(path: str, wanted: object, found: object) -> None:
        if found is _MISSING or _diff(wanted, found, path):
            issues.append(Issue("ASSERTION_FAILED", path, wanted, _projection(found)))

    check("$.status", expect["status"], response.status)
    for name, wanted in expected_headers.items():
        check(_child("$.headers", name), wanted, headers.get(name, _MISSING))
    if "bytes_length" in expect:
        check("$.body.length", expect["bytes_length"], len(response.body))
    if "bytes_sha256" in expect:
        check("$.body.sha256", expect["bytes_sha256"], hashlib.sha256(response.body).hexdigest())
    assertions = [{"path": path, "op": "eq", "value": wanted}
                  for path, wanted in expect.get("json_paths", {}).items()] + expect.get("assertions", [])
    for assertion in assertions:
        _tokens(assertion["path"])
        if assertion["op"] == "eq_var" and assertion["value"] not in variables:
            raise ToolError("UNDEFINED_VARIABLE")
    if not assertions:
        return issues
    value = loads_strict(response.body)
    for assertion in assertions:
        path, operation = assertion["path"], assertion["op"]
        matches = select_path(value, path)
        if operation in ("exists", "absent"):
            if bool(matches) != (operation == "exists"):
                issues.append(Issue("ASSERTION_FAILED", path, {"op": operation}, {"matches": len(matches)}))
            continue
        wanted = variables[assertion["value"]] if operation == "eq_var" else assertion.get("value")
        if not matches:
            issues.append(Issue("ASSERTION_FAILED", path, assertion, {"missing": True}))
        for concrete, item in matches:
            if not _assertion_matches(item, operation, wanted):
                issues.append(Issue("ASSERTION_FAILED", concrete, {"op": operation, "value": wanted}, item))
    return issues


def snapshot(response: HttpResponse, compare: dict) -> dict:
    """保留字段和原文；仅按模式解码或生成字节摘要，不做批准规则替换。"""
    _rules(compare)
    headers = _headers(response.headers)
    mode = compare["mode"]
    if mode == "json":
        value = loads_strict(response.body)
    elif mode == "text":
        try:
            value = response.body.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise ToolError("INVALID_UTF8") from None
    elif mode == "bytes":
        value = {"length": len(response.body), "sha256": hashlib.sha256(response.body).hexdigest()}
    else:
        value = None
    return {"status": response.status,
            "headers": {name.lower(): headers[name.lower()] for name in compare["header_names"] if name.lower() in headers},
            "body": {"kind": mode, "value": value},
            "rule_hits": {group: [{"path": entry["path"], "matches": len(select_path(value, entry["path"]))}
                                  for entry in compare.get(group, [])] for group in _RULE_GROUPS}}
