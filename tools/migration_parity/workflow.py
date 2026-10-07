"""显式单用例工作流：独立断言、捕获/别名和有界轮询。"""

import copy
import re
import uuid
from decimal import Decimal
from urllib.parse import quote

from .compare import _rules, _tokens, check_expect, select_path, snapshot
from .format import canonical_bytes, loads_strict, normalize_case
from .model import Issue, ToolError

_PATH_VARIABLE = re.compile(r"\$\{([A-Za-z][A-Za-z0-9_]{0,63})\}")
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")


class WorkflowError(ToolError):
    """保留部分执行结果供安全报告投影；异常消息仍只含稳定错误码。"""

    def __init__(self, code: str, result: dict):
        super().__init__(code)
        self.result = result


def _variable(name: str, variables: dict) -> object:
    if name not in variables:
        raise ToolError("VARIABLE_UNDEFINED")
    return variables[name]


def _reference(value: object, variables: dict) -> object:
    if type(value) is dict:
        if "$var" in value:
            if set(value) != {"$var"} or type(value["$var"]) is not str:
                raise ToolError("INVALID_VARIABLE")
            return copy.deepcopy(_variable(value["$var"], variables))
        return {key: _reference(item, variables) for key, item in value.items()}
    if type(value) is list:
        return [_reference(item, variables) for item in value]
    return copy.deepcopy(value)


def _fields(fields: dict, variables: dict) -> dict:
    resolved = {}
    for name, field in fields.items():
        items = field if type(field) is list else [field]
        values = [_reference(item, variables) for item in items]
        if any(type(item) not in (str, bool, int, float, Decimal) and item is not None
               for item in values):
            raise ToolError("INVALID_FIELD_VARIABLE")
        resolved[name] = values if type(field) is list else values[0]
    return resolved


def resolve_request(request: dict, variables: dict) -> dict:
    """只解析声明的 path 段和 JSON/字段 $var；其余控制字段原样复制。"""
    result = copy.deepcopy(request)
    segments = result["path"].split("/")
    for index, segment in enumerate(segments):
        match = _PATH_VARIABLE.fullmatch(segment)
        if match:
            value = _variable(match[1], variables)
            if type(value) not in (str, int, float, bool, Decimal):
                raise ToolError("PATH_VARIABLE_TYPE")
            text = value if type(value) is str else canonical_bytes(value).decode("ascii")
            segments[index] = quote(text, safe="")
        elif "${" in segment or "}" in segment:
            raise ToolError("INVALID_VARIABLE")
    result["path"] = "/".join(segments)
    result["query"] = _fields(result["query"], variables)
    body = result.get("body", {})
    if "json" in body:
        body["json"] = _reference(body["json"], variables)
    elif "form" in body:
        body["form"] = _fields(body["form"], variables)
    elif "multipart" in body:
        body["multipart"]["fields"] = _fields(body["multipart"]["fields"], variables)
    return result


def _uuid(value: object) -> bool:
    if type(value) is not str or _UUID.fullmatch(value) is None:
        return False
    try:
        uuid.UUID(value)
        return True
    except ValueError:
        return False


def _capture(value: object, rules: dict, variables: dict) -> tuple[dict, list[Issue]]:
    additions = {}
    issues = []
    for name, rule in rules.items():
        if name in variables or name in additions:
            raise ToolError("DUPLICATE_VARIABLE")
        matches = select_path(value, rule["path"])
        if len(matches) != 1:
            issues.append(Issue("CAPTURE_MATCH", rule["path"], {"matches": 1}, {"matches": len(matches)}))
            continue
        concrete, actual = matches[0]
        kind = rule["type"]
        valid = (_uuid(actual) if kind == "uuid" else
                 type(actual) is str if kind == "string" else type(actual) is int)
        if not valid:
            issues.append(Issue("CAPTURE_TYPE", concrete, kind, actual))
        else:
            additions[name] = copy.deepcopy(actual)
    return additions, issues


def _alias(value: object, rules: list[dict], variables: dict) -> tuple[object, list[Issue]]:
    # 先验证整批关联，失败时绝不把错误对象替换为貌似正确的逻辑 ID。
    changes = []
    issues = []
    for rule in rules:
        variable = _variable(rule["variable"], variables)
        matches = select_path(value, rule["path"])
        if not matches:
            issues.append(Issue("ALIAS_MATCH", rule["path"], {"minimum_matches": 1}, 0))
        for concrete, actual in matches:
            if not _uuid(actual) or type(actual) is not type(variable) or actual != variable:
                issues.append(Issue("ALIAS_MISMATCH", concrete, variable, actual))
            else:
                changes.append((concrete, rule["variable"]))
    if issues:
        return value, issues
    for concrete, name in changes:
        tokens = _tokens(concrete)
        if not tokens:
            value = {"logical_id": name}
        else:
            parent = value
            for token in tokens[:-1]:
                parent = parent[token]
            parent[tokens[-1]] = {"logical_id": name}
    return value, []


def _poll(step: dict, request: dict, send_request, monotonic, sleep, observations: list) -> tuple[object | None, list[Issue]]:
    poll = step["poll"]
    start = monotonic()
    deadline = start + poll["timeout_ms"] / 1000
    order = [canonical_bytes(state) for state in poll["order"]]
    required = {canonical_bytes(state) for state in poll["required"]}
    seen = set()
    last_index = -1
    while True:
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None, [Issue("POLL_TIMEOUT", "$.poll", poll["timeout_ms"],
                                int((monotonic() - start) * 1000))]
        # 该键是执行期给 HTTP closure 的私有预算；用例 schema 禁止声明它。
        response = send_request({**request, "_remaining_s": remaining})
        status_issues = check_expect(response, {"status": step["expect"]["status"]}, {})
        if status_issues:
            return None, status_issues
        body = loads_strict(response.body)
        matches = [select_path(body, path) for path in poll["state_paths"]]
        for path, selected in zip(poll["state_paths"], matches):
            if len(selected) != 1:
                return None, [Issue("POLL_STATE_MATCH", path, {"matches": 1}, {"matches": len(selected)})]
        state = [selected[0][1] for selected in matches]
        observed_at = monotonic()
        elapsed = int((observed_at - start) * 1000)
        observations.append({"step_id": step["step_id"], "state": copy.deepcopy(state),
                             "elapsed_ms": elapsed})
        encoded = canonical_bytes(state)
        if encoded not in order:
            return None, [Issue("POLL_UNKNOWN_STATE", "$.poll.state", poll["order"], state)]
        index = order.index(encoded)
        if index < last_index:
            return None, [Issue("POLL_ORDER", "$.poll.state", poll["order"][last_index], state)]
        last_index = index
        seen.add(encoded)
        if observed_at >= deadline:
            return None, [Issue("POLL_TIMEOUT", "$.poll", poll["timeout_ms"], elapsed)]
        if all(canonical_bytes(state[poll["state_paths"].index(path)]) == canonical_bytes(wanted)
               for path, wanted in poll["until"].items()):
            if required - seen:
                return None, [Issue("POLL_REQUIRED_MISSING", "$.poll.required", poll["required"],
                                    [entry["state"] for entry in observations if entry["step_id"] == step["step_id"]])]
            return response, []
        remaining = deadline - monotonic()
        if remaining <= 0:
            return None, [Issue("POLL_TIMEOUT", "$.poll", poll["timeout_ms"], elapsed)]
        sleep(min(poll["interval_ms"] / 1000, remaining))


def execute_case(case: dict, send_request, *, monotonic, sleep) -> dict:
    """先校验 canonical case，逐步执行；业务失败停止后续步骤，工具错误上抛。"""
    normalized = normalize_case(case)
    # 所有比较规则先预检，避免运行到后续写步骤才发现工具配置错误。
    for step in normalized["steps"]:
        try:
            _rules(step["compare"])
        except ToolError as error:
            if error.code != "ALIAS_NOT_APPLIED":
                raise
    result = {"responses": [], "observations": [], "issues": [], "variables": {}}
    try:
        return _execute_steps(normalized, result, send_request, monotonic, sleep)
    except ToolError as error:
        raise WorkflowError(error.code, result) from None
    except Exception:
        raise WorkflowError("INTERNAL_TOOL_ERROR", result) from None


def _execute_steps(normalized, result, send_request, monotonic, sleep):
    variables = result["variables"]
    for step in normalized["steps"]:
        request = resolve_request(step["request"], variables)
        if "poll" in step:
            response, issues = _poll(step, request, send_request, monotonic, sleep,
                                     result["observations"])
            if issues:
                result["issues"].extend(issues)
                break
        else:
            response = send_request(request)
        issues = check_expect(response, step["expect"], variables)
        if issues:
            result["issues"].extend(issues)
            break
        rules = step["compare"]
        needs_json = bool(step.get("capture") or rules.get("alias_paths"))
        body = loads_strict(response.body) if needs_json else None
        additions, issues = _capture(body, step.get("capture", {}), variables)
        if issues:
            result["issues"].extend(issues)
            break
        alias_value = copy.deepcopy(body) if rules.get("alias_paths") else None
        alias_value, issues = _alias(alias_value, rules.get("alias_paths", []),
                                     {**variables, **additions})
        if issues:
            result["issues"].extend(issues)
            break
        clean_rules = {key: value for key, value in rules.items() if key != "alias_paths"}
        final = snapshot(response, clean_rules)
        if alias_value is not None:
            final["body"]["value"] = alias_value
        variables.update(additions)
        result["responses"].append({"step_id": step["step_id"], "snapshot": final})
    return result
