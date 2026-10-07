"""有界精确 JSON、有限本地 schema 与用例规范化；不加载业务应用。"""

import copy
import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from tools.migration_parity.model import ToolError

MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_JSON_DEPTH = 64
MAX_NUMBER_CHARS = 128
MAX_NUMBER_EXPONENT = 64


def _unique_pairs(pairs: list[tuple[str, object]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ToolError("DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    raise ToolError("NONFINITE_JSON_NUMBER")


def _parse_int(token: str) -> int:
    if len(token) > MAX_NUMBER_CHARS:
        raise ToolError("JSON_NUMBER_LIMIT")
    return int(token)


def _parse_decimal(token: str) -> Decimal:
    if len(token) > MAX_NUMBER_CHARS:
        raise ToolError("JSON_NUMBER_LIMIT")
    if "e" in token.lower() and abs(int(token.lower().split("e")[1])) > MAX_NUMBER_EXPONENT:
        raise ToolError("JSON_NUMBER_LIMIT")
    value = Decimal(token)
    if not value.is_finite():
        raise ToolError("NONFINITE_JSON_NUMBER")
    if abs(value.as_tuple().exponent) > MAX_NUMBER_EXPONENT:
        raise ToolError("JSON_NUMBER_LIMIT")
    return value


def _check_text_depth(text: str) -> None:
    depth = 0
    quoted = escaped = False
    for character in text:
        if quoted:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                quoted = False
        elif character == '"':
            quoted = True
        elif character in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ToolError("JSON_DEPTH_LIMIT")
        elif character in "]}":
            depth -= 1


def _check_unicode(value: object) -> None:
    if isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, list):
        for item in value:
            _check_unicode(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _check_unicode(item)


def loads_strict(raw: bytes) -> object:
    """解析 UTF-8 JSON；重复键、超限与非有限值均为工具错误。"""
    if not isinstance(raw, bytes):
        raise ToolError("INVALID_JSON")
    if len(raw) > MAX_JSON_BYTES:
        raise ToolError("JSON_SIZE_LIMIT")
    try:
        text = raw.decode("utf-8")
        _check_text_depth(text)
        value = json.loads(
            text,
            object_pairs_hook=_unique_pairs,
            parse_int=_parse_int,
            parse_float=_parse_decimal,
            parse_constant=_reject_constant,
        )
        _check_unicode(value)
        return value
    except (ValueError, UnicodeError, InvalidOperation, RecursionError):
        raise ToolError("INVALID_JSON") from None


def _number_text(value: int | float | Decimal) -> str:
    if type(value) is int:
        if abs(value) >= 10**MAX_NUMBER_CHARS:
            raise ToolError("JSON_NUMBER_LIMIT")
        token = str(value)
    else:
        decimal = Decimal(repr(value)) if type(value) is float else value
        if not decimal.is_finite():
            raise ToolError("NONFINITE_JSON_NUMBER")
        sign, digits, exponent = decimal.as_tuple()
        if len(digits) > MAX_NUMBER_CHARS or abs(exponent) > MAX_NUMBER_EXPONENT:
            raise ToolError("JSON_NUMBER_LIMIT")
        if decimal.is_zero():
            return "0"
        # 不用 normalize()/算术，避免当前 Decimal context 对精确值舍入。
        token = format(decimal, "f")
        if "." in token:
            token = token.rstrip("0").rstrip(".")
        if len(token) > MAX_NUMBER_CHARS:
            # 在指数限额内消除 coefficient 尾零，使等值大数有唯一表示。
            while digits[-1] == 0 and exponent < MAX_NUMBER_EXPONENT:
                digits = digits[:-1]
                exponent += 1
            coefficient = ("-" if sign else "") + "".join(str(digit) for digit in digits)
            token = coefficient + (f"e{exponent}" if exponent else "")
    if len(token) > MAX_NUMBER_CHARS:
        raise ToolError("JSON_NUMBER_LIMIT")
    return token


def canonical_bytes(value: object) -> bytes:
    """排序对象键且保留类型、数组顺序和文本；编码同样有大小/深度限制。"""
    output = bytearray()

    def emit(text: str) -> None:
        if len(text) > MAX_JSON_BYTES:
            raise ToolError("JSON_SIZE_LIMIT")
        encoded = text.encode("utf-8")
        if len(output) + len(encoded) > MAX_JSON_BYTES:
            raise ToolError("JSON_SIZE_LIMIT")
        output.extend(encoded)

    def string(text: str) -> None:
        if len(text) > MAX_JSON_BYTES:
            raise ToolError("JSON_SIZE_LIMIT")
        emit(json.dumps(text, ensure_ascii=False))

    def encode(item: object, depth: int) -> None:
        if item is None:
            emit("null")
        elif type(item) is bool:
            emit("true" if item else "false")
        elif type(item) in (int, float, Decimal):
            emit(_number_text(item))
        elif type(item) is str:
            string(item)
        elif type(item) in (list, dict):
            if depth >= MAX_JSON_DEPTH:
                raise ToolError("JSON_DEPTH_LIMIT")
            if type(item) is list:
                emit("[")
                for index, child in enumerate(item):
                    if index:
                        emit(",")
                    encode(child, depth + 1)
                emit("]")
            else:
                if any(type(key) is not str for key in item):
                    raise ToolError("INVALID_JSON_KEY")
                emit("{")
                for index, key in enumerate(sorted(item)):
                    if index:
                        emit(",")
                    string(key)
                    emit(":")
                    encode(item[key], depth + 1)
                emit("}")
        else:
            raise ToolError("INVALID_JSON_TYPE")

    try:
        encode(value, 0)
    except (ValueError, UnicodeError, InvalidOperation, RecursionError):
        raise ToolError("INVALID_JSON") from None
    return bytes(output)


_JSON_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
_SCHEMA_KEYS = {
    "type", "properties", "required", "additionalProperties", "items", "enum", "const",
    "oneOf", "minItems", "minLength", "pattern", "minimum", "maximum", "$ref",
    "$schema", "$defs", "title", "description",
}
_VARIABLE = r"[A-Za-z][A-Za-z0-9_]{0,63}"
_JSON_PATH = r"\$(?:\.[A-Za-z_][A-Za-z0-9_-]*|\[(?:0|[1-9][0-9]*|\*)\])*"


def _is_number(value: object) -> bool:
    return type(value) in (int, float, Decimal)


def _type_matches(value: object, name: str) -> bool:
    if name == "number":
        return _is_number(value)
    if name == "integer":
        return _is_number(value) and value == int(value)
    return type(value) is {
        "object": dict, "array": list, "string": str, "boolean": bool, "null": type(None),
    }[name]


def _json_equal(left: object, right: object) -> bool:
    if _is_number(left) and _is_number(right):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_json_equal(a, b) for a, b in zip(left, right))
    return left == right


def _resolve_schema_ref(reference: str, root: dict) -> dict:
    if not isinstance(reference, str) or not reference.startswith("#/$defs/"):
        raise ToolError("INVALID_SCHEMA_REFERENCE")
    target = root
    for token in reference[2:].split("/"):
        if re.search(r"~(?![01])", token):
            raise ToolError("INVALID_SCHEMA_REFERENCE")
        token = token.replace("~1", "/").replace("~0", "~")
        if not isinstance(target, dict) or token not in target:
            raise ToolError("INVALID_SCHEMA_REFERENCE")
        target = target[token]
    if not isinstance(target, dict):
        raise ToolError("INVALID_SCHEMA_REFERENCE")
    return target


def _check_schema(root: dict) -> None:
    """预检整个 schema，包括未被当前数据命中的分支；不获取远程资源。"""
    canonical_bytes(root)
    visited: set[int] = set()

    def check(schema: dict, active: set[int]) -> None:
        if not isinstance(schema, dict):
            raise ToolError("INVALID_SCHEMA")
        if id(schema) in active:
            raise ToolError("SCHEMA_REFERENCE_CYCLE")
        if id(schema) in visited:
            return
        if len(active) >= MAX_JSON_DEPTH:
            raise ToolError("SCHEMA_DEPTH_LIMIT")
        if schema.keys() - _SCHEMA_KEYS:
            raise ToolError("UNSUPPORTED_SCHEMA_KEYWORD")
        branch = active | {id(schema)}
        for name in ("$schema", "title", "description"):
            if name in schema and not isinstance(schema[name], str):
                raise ToolError("INVALID_SCHEMA")
        if "$schema" in schema and schema["$schema"] != "https://json-schema.org/draft/2020-12/schema":
            raise ToolError("INVALID_SCHEMA")
        if "type" in schema:
            names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
            if not names or any(not isinstance(name, str) or name not in _JSON_TYPES for name in names):
                raise ToolError("INVALID_SCHEMA")
        for name in ("minItems", "minLength"):
            if name in schema and (type(schema[name]) is not int or schema[name] < 0):
                raise ToolError("INVALID_SCHEMA")
        for name in ("minimum", "maximum"):
            if name in schema and not _is_number(schema[name]):
                raise ToolError("INVALID_SCHEMA")
        if "pattern" in schema:
            try:
                if not isinstance(schema["pattern"], str):
                    raise ToolError("INVALID_SCHEMA")
                re.compile(schema["pattern"])
            except re.error:
                raise ToolError("INVALID_SCHEMA") from None
        if "required" in schema:
            required = schema["required"]
            if (not isinstance(required, list) or any(not isinstance(k, str) for k in required)
                    or len(set(required)) != len(required)):
                raise ToolError("INVALID_SCHEMA")
        if "enum" in schema and (not isinstance(schema["enum"], list) or not schema["enum"]):
            raise ToolError("INVALID_SCHEMA")
        for name in ("properties", "$defs"):
            if name in schema:
                if not isinstance(schema[name], dict):
                    raise ToolError("INVALID_SCHEMA")
                for child in schema[name].values():
                    check(child, branch)
        if "oneOf" in schema:
            if not isinstance(schema["oneOf"], list) or not schema["oneOf"]:
                raise ToolError("INVALID_SCHEMA")
            for child in schema["oneOf"]:
                check(child, branch)
        if "items" in schema:
            check(schema["items"], branch)
        if "additionalProperties" in schema and type(schema["additionalProperties"]) is not bool:
            check(schema["additionalProperties"], branch)
        if "$ref" in schema:
            check(_resolve_schema_ref(schema["$ref"], root), branch)
        visited.add(id(schema))

    check(root, set())


def _matches(value: object, schema: dict, root: dict) -> bool:
    if "$ref" in schema and not _matches(value, _resolve_schema_ref(schema["$ref"], root), root):
        return False
    if "type" in schema:
        names = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_type_matches(value, name) for name in names):
            return False
    if "const" in schema and not _json_equal(value, schema["const"]):
        return False
    if "enum" in schema and not any(_json_equal(value, item) for item in schema["enum"]):
        return False
    if "oneOf" in schema and sum(_matches(value, child, root) for child in schema["oneOf"]) != 1:
        return False
    if isinstance(value, dict):
        if any(key not in value for key in schema.get("required", [])):
            return False
        properties = schema.get("properties", {})
        for key, item in value.items():
            if key in properties:
                if not _matches(item, properties[key], root):
                    return False
            else:
                additional = schema.get("additionalProperties", True)
                if additional is False or (isinstance(additional, dict) and not _matches(item, additional, root)):
                    return False
    elif isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            return False
        if "items" in schema and not all(_matches(item, schema["items"], root) for item in value):
            return False
    elif isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            return False
        if "pattern" in schema and re.search(schema["pattern"], value) is None:
            return False
    elif _is_number(value):
        if "minimum" in schema and value < schema["minimum"]:
            return False
        if "maximum" in schema and value > schema["maximum"]:
            return False
    return True


def validate_schema(value: object, schema: dict) -> None:
    """验证支持的 schema 子集；不支持的配置与不匹配数据均明确失败。"""
    _check_schema(schema)
    canonical_bytes(value)
    if not _matches(value, schema, schema):
        raise ToolError("SCHEMA_VALIDATION")


def _object(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties,
            "required": list(properties) if required is None else required,
            "additionalProperties": False}


def _array(items: dict, minimum: int = 0) -> dict:
    return {"type": "array", "items": items, "minItems": minimum}


def _ref(name: str) -> dict:
    return {"$ref": f"#/$defs/{name}"}


def _mapping(values: dict) -> dict:
    return {"type": "object", "additionalProperties": values}


def _suite_schema() -> dict:
    text = {"type": "string", "minLength": 1}
    scalar = {"type": ["string", "number", "boolean", "null"]}
    path = {"type": "string", "pattern": "^" + _JSON_PATH + "$"}
    variable = {"type": "string", "pattern": "^" + _VARIABLE + "$"}
    headers = _mapping({"type": "string"})
    fields = _mapping({"oneOf": [scalar, _array(scalar), _ref("variable")]})
    reason = {"path": path, "reason": text, "approval": text}
    defs = {
        "variable": _object({"$var": variable}),
        "body": {"oneOf": [
            _object({"json": {}}), _object({"form": fields}),
            _object({"multipart": _object({"fields": fields, "files": _array(_object({
                "field": text, "path": text, "filename": text, "content_type": text,
            }), 1)})}),
        ]},
        "request": _object({
            "method": {"enum": ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]},
            "path": {"type": "string", "pattern": r"^/api/v1(?:/|$)"},
            "query": fields, "headers": headers,
            "identity": {"enum": ["none", "admin", "user", "expired", "invalid"]},
            "body": _ref("body"),
        }, ["method", "path", "query", "headers", "identity"]),
        "assertion": {"oneOf": [
            _object({"path": path, "op": {"enum": ["exists", "absent", "uuid", "iso8601"]}}),
            _object({"path": path, "op": {"const": "type"}, "value": {"enum": sorted(_JSON_TYPES)}}),
            _object({"path": path, "op": {"const": "length"}, "value": {"type": "integer", "minimum": 0}}),
            _object({"path": path, "op": {"const": "eq"}, "value": {}}),
            _object({"path": path, "op": {"const": "eq_var"}, "value": variable}),
        ]},
        "expect": _object({
            "status": {"type": "integer", "minimum": 100, "maximum": 599},
            "json_paths": _mapping({}), "assertions": _array(_ref("assertion")), "headers": headers,
            "bytes_sha256": {"type": "string", "pattern": r"^[0-9a-f]{64}(?![\s\S])"},
            "bytes_length": {"type": "integer", "minimum": 0},
        }, ["status"]),
        "compare": _object({
            "mode": {"enum": ["json", "text", "bytes", "status_only"]},
            "header_names": _array(text, 1), "ignore_paths": _array(_object(reason)),
            "allow_extra_paths": _array(_object({**reason, "side": {"enum": ["python", "java", "both"]}, "exit_condition": text})),
            "time_paths": _array(_object(reason)),
            "numeric_tolerances": _array(_object({**reason, "absolute": {
                "type": "string", "pattern": r"^(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?![\s\S])",
            }})),
            "alias_paths": _array(_object({"path": path, "variable": variable})),
        }, ["mode", "header_names", "ignore_paths", "allow_extra_paths"]),
        "capture": _mapping(_object({"path": path, "type": {"enum": ["uuid", "string", "integer"]}})),
        "poll": _object({
            "state_paths": _array(path, 1), "order": _array(_array(scalar, 1), 1),
            "required": _array(_array(scalar, 1)), "until": _mapping(scalar),
            "interval_ms": {"type": "integer", "minimum": 10, "maximum": 120000},
            "timeout_ms": {"type": "integer", "minimum": 10, "maximum": 120000},
        }),
    }
    defs["step"] = _object({
        "step_id": text, "request": _ref("request"), "expect": _ref("expect"),
        "compare": _ref("compare"), "capture": _ref("capture"), "poll": _ref("poll"),
    }, ["step_id", "request", "expect", "compare"])
    common = {
        "case_id": text, "capability_ids": _array(text, 1), "unit": {"enum": ["A", "B", "C", "R"]},
        "coverage_class": {"enum": ["dual", "delegated_python"]}, "description": text,
        "isolation": {"const": "fresh_fixture"}, "limitations": _array(text),
    }
    defs["case"] = {"oneOf": [
        _object({**common, "request": _ref("request"), "expect": _ref("expect"), "compare": _ref("compare")}),
        _object({**common, "steps": _array(_ref("step"), 1)}),
    ]}
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": "Java/Python HTTP 契约用例格式 v1",
        "$defs": defs,
        **_object({
            "schema_version": {"type": "integer", "const": 1}, "contract_revision": text,
            "fixture_set": text, "dependency_profile": text, "cases": _array(_ref("case"), 1),
        }, ["schema_version", "contract_revision", "fixture_set", "cases"]),
    }


_SCHEMA = _suite_schema()


def _require_unique(values: list, code: str) -> None:
    if len(set(values)) != len(values):
        raise ToolError(code)


def _check_json_path(path: str) -> None:
    if not re.fullmatch(_JSON_PATH, path):
        raise ToolError("INVALID_JSON_PATH")


def _check_headers(headers: dict[str, str]) -> None:
    _require_unique([name.lower() for name in headers], "DUPLICATE_HEADER")
    for name, value in headers.items():
        if not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name) or re.search(r"[\x00-\x1f\x7f]", value):
            raise ToolError("INVALID_HEADER")


def _request_references(value: object) -> set[str]:
    result = set()
    if isinstance(value, dict):
        if "$var" in value:
            if set(value) != {"$var"} or not isinstance(value["$var"], str) or not re.fullmatch(_VARIABLE, value["$var"]):
                raise ToolError("INVALID_VARIABLE")
            result.add(value["$var"])
        else:
            for item in value.values():
                result.update(_request_references(item))
    elif isinstance(value, list):
        for item in value:
            result.update(_request_references(item))
    return result


def _check_request(request: dict, variables: set[str]) -> None:
    path = request["path"]
    if re.search(r"[\s\x00-\x1f\x7f\\?#]", path) or re.search(r"%(?![0-9A-Fa-f]{2})", path):
        raise ToolError("INVALID_REQUEST_PATH")
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or not re.match(r"^/api/v1(?:/|$)", path):
        raise ToolError("INVALID_REQUEST_PATH")
    references = _request_references(request)
    for segment in path.split("/"):
        try:
            decoded = unquote(segment, errors="strict")
        except UnicodeError:
            raise ToolError("INVALID_REQUEST_PATH") from None
        if decoded in (".", "..") or re.search(r"[/\\\x00-\x1f\x7f]", decoded):
            raise ToolError("INVALID_REQUEST_PATH")
        if "${" in segment:
            variable = re.fullmatch(r"\$\{(" + _VARIABLE + r")\}", segment)
            if variable is None:
                raise ToolError("INVALID_VARIABLE")
            references.add(variable[1])
        elif "{" in segment or "}" in segment:
            raise ToolError("INVALID_VARIABLE")
    if not references <= variables:
        raise ToolError("UNDEFINED_VARIABLE")
    _check_headers(request["headers"])
    if any(name.lower() in ("authorization", "proxy-authorization") for name in request["headers"]):
        raise ToolError("INLINE_CREDENTIAL")
    multipart = request.get("body", {}).get("multipart")
    if multipart is not None:
        for file in multipart["files"]:
            path = PurePosixPath(file["path"])
            if path.is_absolute() or ".." in path.parts or not path.parts or "\\" in file["path"]:
                raise ToolError("INVALID_FIXTURE_PATH")
            if any(re.search(r"[\x00-\x1f\x7f]", value) for value in file.values()):
                raise ToolError("INVALID_FIXTURE_PATH")


def _check_poll(poll: dict) -> None:
    paths = poll["state_paths"]
    _require_unique(paths, "DUPLICATE_POLL_PATH")
    for path in paths:
        _check_json_path(path)
    states = [canonical_bytes(state) for state in poll["order"]]
    _require_unique(states, "DUPLICATE_POLL_STATE")
    required = [canonical_bytes(state) for state in poll["required"]]
    _require_unique(required, "DUPLICATE_POLL_STATE")
    if (any(len(state) != len(paths) for state in poll["order"] + poll["required"])
            or not set(required) <= set(states) or poll["interval_ms"] > poll["timeout_ms"]
            or not poll["until"] or not set(poll["until"]) <= set(paths)):
        raise ToolError("INVALID_POLL")
    if not any(all(_json_equal(state[paths.index(path)], value) for path, value in poll["until"].items())
               for state in poll["order"]):
        raise ToolError("INVALID_POLL")


def _normalize_valid_case(case: dict) -> dict:
    result = copy.deepcopy(case)
    if "steps" not in result:
        step = {name: result.pop(name) for name in ("request", "expect", "compare")}
        result["steps"] = [{"step_id": "request", **step}]
    _require_unique(result["capability_ids"], "DUPLICATE_CAPABILITY_ID")
    _require_unique([step["step_id"] for step in result["steps"]], "DUPLICATE_STEP_ID")
    if (result["unit"] == "R") != (result["coverage_class"] == "delegated_python"):
        raise ToolError("INVALID_COVERAGE_CLASS")
    variables: set[str] = set()
    for step in result["steps"]:
        _check_request(step["request"], variables)
        expect, comparison = step["expect"], step["compare"]
        for path in expect.get("json_paths", {}):
            _check_json_path(path)
        _check_headers(expect.get("headers", {}))
        for assertion in expect.get("assertions", []):
            _check_json_path(assertion["path"])
            if assertion["op"] == "eq_var" and assertion["value"] not in variables:
                raise ToolError("UNDEFINED_VARIABLE")
        capture = step.get("capture", {})
        for name, rule in capture.items():
            if not re.fullmatch(_VARIABLE, name):
                raise ToolError("INVALID_VARIABLE")
            _check_json_path(rule["path"])
        if variables & capture.keys():
            raise ToolError("DUPLICATE_VARIABLE")
        available = variables | capture.keys()
        header_names = [name.lower() for name in comparison["header_names"]]
        _require_unique(header_names, "DUPLICATE_HEADER")
        _check_headers(dict.fromkeys(header_names, ""))
        if "content-type" not in header_names:
            raise ToolError("MISSING_CONTENT_TYPE_RULE")
        for name in ("ignore_paths", "allow_extra_paths", "time_paths", "numeric_tolerances", "alias_paths"):
            rules = comparison.get(name, [])
            _require_unique([rule["path"] for rule in rules], "DUPLICATE_PATH_RULE")
            if rules and comparison["mode"] != "json":
                raise ToolError("INVALID_COMPARISON_RULE")
            for rule in rules:
                _check_json_path(rule["path"])
                if name == "numeric_tolerances":
                    _parse_decimal(rule["absolute"])
                if name == "alias_paths" and rule["variable"] not in available:
                    raise ToolError("UNDEFINED_VARIABLE")
        if comparison["mode"] == "status_only":
            if not result["limitations"] or expect["status"] < 400 or "$.error.code" not in expect.get("json_paths", {}):
                raise ToolError("INVALID_STATUS_ONLY_CASE")
        if "poll" in step:
            _check_poll(step["poll"])
        variables.update(capture)
    return result


def normalize_case(case: dict) -> dict:
    """验证并复制单个用例，短格式统一展开为 request 步骤。"""
    canonical_bytes(case)
    if not _matches(case, _SCHEMA["$defs"]["case"], _SCHEMA):
        raise ToolError("SCHEMA_VALIDATION")
    return _normalize_valid_case(case)


def load_suite(raw: bytes) -> dict:
    """完整校验控制格式及跨字段关系，不读取业务资源或执行用例。"""
    document = loads_strict(raw)
    validate_schema(document, _SCHEMA)
    _require_unique([case["case_id"] for case in document["cases"]], "DUPLICATE_CASE_ID")
    document["cases"] = [_normalize_valid_case(case) for case in document["cases"]]
    document.setdefault("dependency_profile", "none-v1")
    return document


def _emit_schema_main() -> int:
    import sys

    if sys.argv[1:] != ["--emit-schema"]:
        sys.stderr.write('{"error":{"code":"INVALID_ARGUMENTS"}}\n')
        return 2
    _check_schema(_SCHEMA)
    sys.stdout.buffer.write(canonical_bytes(_SCHEMA) + b"\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(_emit_schema_main())
