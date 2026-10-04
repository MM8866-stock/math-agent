"""纯内存工作流与可控时钟；不访问业务环境。"""
import copy
import unittest

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import HttpResponse, ToolError
from tools.migration_parity.tests.support import BASE_CASE
from tools.migration_parity.workflow import execute_case, resolve_request

ID1 = "00000000-0000-0000-0000-000000000001"
ID2 = "00000000-0000-0000-0000-000000000002"


def response(value, status=200):
    """构造一条最小响应。"""
    return HttpResponse(status, {"content-type": "application/json"}, canonical_bytes(value))


def workflow(*steps):
    """构造一个最小工作流。"""
    case = copy.deepcopy(BASE_CASE)
    for key in ("request", "expect", "compare"):
        case.pop(key)
    case["steps"] = list(steps)
    return case


def step(name, *, expect=None, capture=None, alias=None, poll=None, request=None):
    """构造一个步骤。"""
    result = {"step_id": name, "request": copy.deepcopy(request or BASE_CASE["request"]),
              "expect": expect or {"status": 200}, "compare": copy.deepcopy(BASE_CASE["compare"])}
    if capture is not None:
        result["capture"] = capture
    if alias is not None:
        result["compare"]["alias_paths"] = alias
    if poll is not None:
        result["poll"] = poll
    return result


class FakeClock:
    """可控时钟，用于轮询测试。"""
    def __init__(self):
        self.now = 0.0
    def monotonic(self):
        """返回当前虚拟时间。"""
        return self.now
    def sleep(self, seconds):
        """把虚拟时间向前推进。"""
        self.now += seconds


def run(case, sender, clock=None):
    """按给定用例与发送器执行工作流。"""
    clock = clock or FakeClock()
    return execute_case(case, sender, monotonic=clock.monotonic, sleep=clock.sleep)


class ResolveTests(unittest.TestCase):
    """请求模板变量解析的回归。"""
    def test_resolve_preserves_json_type_and_quotes_path_segment(self):
        """解析保留 JSON 类型，并对路径片段做转义。"""
        request = copy.deepcopy(BASE_CASE["request"])
        request["path"] = "/api/v1/papers/${paper}"
        request["body"] = {"json": {"version": {"$var": "revision"},
                                    "nested": [True, {"$var": "flag"}],
                                    "literal": "${paper}"}}
        request["query"] = {"versions": [{"$var": "revision"}, 3]}
        variables = {"paper": "a/b", "revision": 2, "flag": False}
        before = copy.deepcopy((request, variables))
        result = resolve_request(request, variables)
        self.assertEqual(result["path"], "/api/v1/papers/a%2Fb")
        self.assertIs(type(result["body"]["json"]["version"]), int)
        self.assertIs(result["body"]["json"]["nested"][1], False)
        self.assertEqual(result["body"]["json"]["literal"], "${paper}")
        self.assertEqual(result["query"]["versions"], [2, 3])
        self.assertEqual((request, variables), before)

    def test_form_and_multipart_only_replace_declared_fields(self):
        """表单与 multipart 只替换声明的字段。"""
        for kind in ("form", "multipart"):
            request = copy.deepcopy(BASE_CASE["request"])
            fields = {"v": {"$var": "revision"}, "items": ["plain", {"$var": "flag"}]}
            request["body"] = {kind: fields if kind == "form" else {
                "fields": fields, "files": [{"field": "file", "path": "${revision}.pdf",
                                           "filename": "${revision}", "content_type": "application/pdf"}]}}
            resolved = resolve_request(request, {"revision": 2, "flag": False})
            content = resolved["body"][kind]
            self.assertEqual((content if kind == "form" else content["fields"])["items"], ["plain", False])
            if kind == "multipart":
                self.assertEqual(content["files"], request["body"][kind]["files"])

    def test_undefined_and_non_scalar_path_are_tool_errors(self):
        """未定义或非标量路径属于工具错误。"""
        request = copy.deepcopy(BASE_CASE["request"])
        request["path"] += "/${id}"
        for variables, code in (({}, "VARIABLE_UNDEFINED"), ({"id": [1]}, "PATH_VARIABLE_TYPE"),
                                ({"id": None}, "PATH_VARIABLE_TYPE")):
            with self.subTest(variables=variables), self.assertRaises(ToolError) as caught:
                resolve_request(request, variables)
            self.assertEqual(caught.exception.code, code)
        request["path"] = BASE_CASE["request"]["path"]
        request["body"] = {"json": {"id": {"$var": "missing"}}}
        with self.assertRaises(ToolError):
            resolve_request(request, {})


class WorkflowTests(unittest.TestCase):
    """用例执行、捕获与断言顺序的回归。"""
    def test_short_case_and_repeated_runs_are_isolated(self):
        """短用例与重复执行之间互不影响。"""
        case = copy.deepcopy(BASE_CASE)
        original = copy.deepcopy(case)
        for _ in range(2):
            result = run(case, lambda req: response({"status": "ok"}))
            self.assertEqual(result["variables"], {})
            self.assertEqual(result["observations"], [])
            self.assertEqual(result["issues"], [])
            self.assertEqual([entry["step_id"] for entry in result["responses"]], ["request"])
        self.assertEqual(case, original)

    def test_invalid_case_is_rejected_before_sending(self):
        """非法用例在发送之前就被拒绝。"""
        calls = []
        for bad in (dict(BASE_CASE, unknown=True), dict(BASE_CASE, request={
                **BASE_CASE["request"], "_remaining_s": 2})):
            with self.assertRaises(ToolError):
                run(bad, lambda req: calls.append(req))
        self.assertEqual(calls, [])

    def test_rule_conflict_is_tool_error_before_any_request(self):
        """规则冲突在任何请求之前报错。"""
        bad = step("first", capture={"id": {"path": "$.id", "type": "uuid"}},
                   alias=[{"path": "$.id", "variable": "id"}])
        bad["compare"]["ignore_paths"] = [{"path": "$.id", "reason": "test", "approval": "test"}]
        calls = []
        with self.assertRaises(ToolError) as caught:
            run(workflow(step("write"), bad), lambda req: calls.append(req))
        self.assertEqual(caught.exception.code, "CONFLICTING_RULES")
        self.assertEqual(calls, [])

    def test_write_read_revision_chain_and_explicit_readback(self):
        """写入与读取的修订链及显式读回。"""
        create = step("create", capture={"paper": {"path": "$.id", "type": "uuid"},
                                          "revision": {"path": "$.revision", "type": "integer"}},
                      alias=[{"path": "$.id", "variable": "paper"}])
        update_request = copy.deepcopy(BASE_CASE["request"])
        update_request.update(method="PATCH", path="/api/v1/papers/${paper}",
                              body={"json": {"version": {"$var": "revision"}}})
        update = step("update", request=update_request,
                      expect={"status": 200, "json_paths": {"$.revision": 3}},
                      capture={"next_revision": {"path": "$.revision", "type": "integer"}},
                      alias=[{"path": "$.id", "variable": "paper"}])
        read = step("read", expect={"status": 200, "assertions": [
            {"path": "$.id", "op": "eq_var", "value": "paper"},
            {"path": "$.revision", "op": "eq_var", "value": "next_revision"}]},
            alias=[{"path": "$.id", "variable": "paper"}])
        case = workflow(create, update, read)
        calls = []
        def sender(req):
            calls.append(req)
            if len(calls) == 1:
                return response({"id": ID1, "revision": 2})
            if len(calls) == 2:
                self.assertEqual(req["path"], "/api/v1/papers/" + ID1)
                self.assertIs(type(req["body"]["json"]["version"]), int)
                self.assertEqual(req["body"]["json"]["version"], 2)
                return response({"id": ID1, "revision": 3})
            return response({"id": ID1, "revision": 3})
        result = run(case, sender)
        self.assertEqual(result["issues"], [])
        self.assertEqual(len(calls), 3)
        self.assertEqual(result["variables"], {"paper": ID1, "revision": 2, "next_revision": 3})
        self.assertEqual(result["responses"][0]["snapshot"]["body"]["value"],
                         {"id": {"logical_id": "paper"}, "revision": 2})
        self.assertEqual(result["responses"][2]["snapshot"]["body"]["value"]["id"],
                         {"logical_id": "paper"})

    def test_wrong_revision_blocks_following_read(self):
        """修订不符会阻断后续读取。"""
        patch = copy.deepcopy(BASE_CASE["request"])
        patch.update(method="PATCH", body={"json": {"version": {"$var": "revision"}}})
        case = workflow(step("create", capture={"revision": {"path": "$.revision", "type": "integer"}}),
                        step("update", request=patch, expect={"status": 200}), step("read"))
        calls = []
        def sender(req):
            calls.append(req)
            if len(calls) == 1:
                return response({"revision": 1})
            self.assertEqual(req["body"]["json"]["version"], 1)
            return response({"error": {"code": "REVISION_CONFLICT"}}, 409)
        result = run(case, sender)
        self.assertEqual(len(calls), 2)
        self.assertEqual([issue.code for issue in result["issues"]], ["ASSERTION_FAILED"])
        self.assertEqual([entry["step_id"] for entry in result["responses"]], ["create"])

    def test_failed_assertion_precedes_capture_alias_and_stops_next_write(self):
        """断言失败先于捕获别名，并停止后续写入。"""
        first = step("first", expect={"status": 200, "json_paths": {"$.id": ID1}},
                     capture={"id": {"path": "$.id", "type": "uuid"}},
                     alias=[{"path": "$.id", "variable": "id"}])
        calls = []
        result = run(workflow(first, step("write")),
                     lambda req: (calls.append(req), response({"id": ID2}))[1])
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["variables"], {})
        self.assertEqual(result["responses"], [])
        self.assertIn("ASSERTION_FAILED", [issue.code for issue in result["issues"]])

    def test_repeated_capture_runs_have_independent_variables(self):
        """重复执行的捕获变量相互独立。"""
        case = workflow(step("create", capture={"id": {"path": "$.id", "type": "uuid"}}))
        first = run(case, lambda req: response({"id": ID1}))
        second = run(case, lambda req: response({"id": ID2}))
        self.assertEqual(first["variables"], {"id": ID1})
        self.assertEqual(second["variables"], {"id": ID2})
        self.assertEqual(first["issues"], second["issues"])

    def test_wrong_object_reference_stops_workflow(self):
        """对象引用不符会中断工作流。"""
        case = workflow(step("create", capture={"job": {"path": "$.id", "type": "uuid"}}),
                        step("read", expect={"status": 200, "assertions": [
                            {"path": "$.id", "op": "eq_var", "value": "job"}]}),
                        step("write"))
        ids = iter([ID1, ID2])
        calls = []
        result = run(case, lambda req: (calls.append(req), response({"id": next(ids)}))[1])
        self.assertEqual(len(calls), 2)
        self.assertTrue(result["issues"])

    def test_capture_type_uniqueness_and_alias_wrong_object(self):
        """捕获类型唯一，别名指向错误对象即失败。"""
        for payload, rule in (({"id": "bad"}, {"path": "$.id", "type": "uuid"}),
                              ({"id": True}, {"path": "$.id", "type": "integer"}),
                              ({"id": 1}, {"path": "$.id", "type": "string"}),
                              ({}, {"path": "$.id", "type": "uuid"}),
                              ({"ids": [ID1, ID2]}, {"path": "$.ids[*]", "type": "uuid"})):
            with self.subTest(payload=payload):
                result = run(workflow(step("first", capture={"id": rule}), step("write")),
                             lambda req: response(payload))
                self.assertTrue(result["issues"])
                self.assertEqual(result["variables"], {})
        for actual in (ID2, "not-a-uuid"):
            result = run(workflow(step("first", capture={"id": {"path": "$.id", "type": "uuid"}}),
                                  step("read", alias=[{"path": "$.id", "variable": "id"}]),
                                  step("write")),
                         lambda req, values=iter([ID1, actual]): response({"id": next(values)}))
            self.assertTrue(result["issues"])
            self.assertEqual(len(result["responses"]), 1)
        result = run(workflow(step("first", capture={"id": {"path": "$.id", "type": "string"}},
                                    alias=[{"path": "$.id", "variable": "id"}])),
                     lambda req: response({"id": "logical-id"}))
        self.assertTrue(result["issues"])

    def test_root_alias_and_unrelated_uuid_are_not_overwritten(self):
        """根别名与无关 UUID 不会被覆盖。"""
        case = workflow(step("create", capture={"id": {"path": "$", "type": "uuid"}},
                             alias=[{"path": "$", "variable": "id"}]))
        result = run(case, lambda req: response(ID1))
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["responses"][0]["snapshot"]["body"]["value"], {"logical_id": "id"})
        other = workflow(step("create", capture={"id": {"path": "$.id", "type": "uuid"}},
                              alias=[{"path": "$.id", "variable": "id"}]))
        result = run(other, lambda req: response({"id": ID1, "unrelated": ID2}))
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["responses"][0]["snapshot"]["body"]["value"]["unrelated"], ID2)

    def test_duplicate_capture_and_undefined_reference_fail_before_any_send(self):
        """重复捕获与未定义引用在任何发送之前失败。"""
        first = step("first", capture={"id": {"path": "$.id", "type": "uuid"}})
        bad_cases = [workflow(first, step("again", capture={"id": {"path": "$.id", "type": "uuid"}})),
                     workflow(step("read", expect={"status": 200, "assertions": [
                         {"path": "$.id", "op": "eq_var", "value": "missing"}]})),
                     workflow(step("read", alias=[{"path": "$.id", "variable": "missing"}]))]
        for case in bad_cases:
            calls = []
            with self.assertRaises(ToolError):
                run(case, lambda req: calls.append(req))
            self.assertEqual(calls, [])

    def test_ignore_and_status_only_do_not_weaken_independent_expect(self):
        """ignore 与 status_only 不会削弱独立的 expect。"""
        case = copy.deepcopy(BASE_CASE)
        case["compare"]["ignore_paths"] = [{"path": "$.status", "reason": "test", "approval": "test"}]
        result = run(case, lambda req: response({"status": "wrong"}))
        self.assertTrue(result["issues"])
        self.assertEqual(result["responses"], [])

    def test_status_only_still_enforces_error_code(self):
        """status_only 仍强制校验错误码。"""
        case = copy.deepcopy(BASE_CASE)
        case["limitations"] = ["limited failure"]
        case["expect"] = {"status": 403, "json_paths": {"$.error.code": "DENIED"}}
        case["compare"]["mode"] = "status_only"
        result = run(case, lambda req: response({"error": {"code": "WRONG"}}, 403))
        self.assertEqual([issue.code for issue in result["issues"]], ["ASSERTION_FAILED"])
        self.assertEqual(result["responses"], [])

    def test_unmatched_single_side_rule_only_records_hits(self):
        """单侧规则未命中时只记录命中数。"""
        case = copy.deepcopy(BASE_CASE)
        case["compare"]["ignore_paths"] = [{"path": "$.missing", "reason": "test", "approval": "test"}]
        result = run(case, lambda req: response({"status": "ok"}))
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["responses"][0]["snapshot"]["rule_hits"]["ignore_paths"],
                         [{"path": "$.missing", "matches": 0}])

    def test_transport_tool_error_propagates(self):
        """传输层工具错误会向上传播。"""
        with self.assertRaises(ToolError) as caught:
            run(copy.deepcopy(BASE_CASE), lambda req: (_ for _ in ()).throw(ToolError("HTTP_DEADLINE")))
        self.assertEqual(caught.exception.code, "HTTP_DEADLINE")


class PollTests(unittest.TestCase):
    """轮询语义的回归。"""
    def poll(self, states, required=(), *, timeout_ms=50, sender=None):
        """按给定响应序列执行轮询。"""
        clock = FakeClock()
        pending = iter(states)
        last = [states[-1]]
        calls = []
        def respond(request):
            calls.append(request)
            if sender:
                return sender(request)
            last[0] = next(pending, last[0])
            return response({"status": last[0]})
        poll = {"state_paths": ["$.status"], "order": [["queued"], ["running"], ["review"], ["done"]],
                "required": list(required), "until": {"$.status": "done"},
                "interval_ms": 10, "timeout_ms": timeout_ms}
        case = workflow(step("poll", expect={"status": 200, "json_paths": {"$.status": "done"}},
                             poll=poll))
        return run(case, respond, clock), calls, clock

    def test_fast_states_and_required_checkpoint(self):
        """快速状态与必需检查点。"""
        result, calls, _ = self.poll(["queued", "done"])
        self.assertEqual(result["issues"], [])
        self.assertEqual([entry["state"] for entry in result["observations"]], [["queued"], ["done"]])
        self.assertEqual([entry["elapsed_ms"] for entry in result["observations"]], [0, 10])
        self.assertEqual(len(result["responses"]), 1)
        self.assertEqual(len(calls), 2)
        self.assertTrue(self.poll(["queued", "done"], [["review"]])[0]["issues"])
        self.assertEqual(self.poll(["review", "done"], [["review"]])[0]["issues"], [])

    def test_backward_unknown_missing_and_timeout(self):
        """状态回退、未知、缺失与超时都被拒绝。"""
        for states in (["running", "queued"], ["unknown"], ["queued"]):
            result, _, _ = self.poll(states)
            self.assertTrue(result["issues"])
            self.assertEqual(result["responses"], [])
        result, calls, _ = self.poll(["queued"])
        self.assertIn("POLL_TIMEOUT", [issue.code for issue in result["issues"]])
        self.assertGreater(len(calls), 1)
        missing = workflow(step("poll", poll={
            "state_paths": ["$.status"], "order": [["queued"], ["done"]], "required": [],
            "until": {"$.status": "done"}, "interval_ms": 10, "timeout_ms": 50}))
        result = run(missing, lambda req: response({}))
        self.assertTrue(result["issues"])

    def test_poll_http_status_is_checked_each_time(self):
        """每轮轮询都校验 HTTP 状态。"""
        calls = []
        result, _, _ = self.poll(["queued", "done"], sender=lambda req: (
            calls.append(req), response({"status": "queued"}, 503))[1])
        self.assertEqual(len(calls), 1)
        self.assertIn("ASSERTION_FAILED", [issue.code for issue in result["issues"]])

    def test_budget_decreases_and_transport_errors_propagate(self):
        """预算递减，且传输错误向上传播。"""
        result, calls, _ = self.poll(["queued", "running", "done"])
        self.assertEqual(result["issues"], [])
        remaining = [request["_remaining_s"] for request in calls]
        self.assertEqual(len(remaining), 3)
        self.assertTrue(all(a > b > 0 for a, b in zip(remaining, remaining[1:])))
        with self.assertRaises(ToolError) as caught:
            self.poll(["queued"], sender=lambda req: (_ for _ in ()).throw(ToolError("HTTP_DEADLINE")))
        self.assertEqual(caught.exception.code, "HTTP_DEADLINE")

    def test_only_final_response_runs_expect_and_capture(self):
        """只有最终响应才执行 expect 与 capture。"""
        poll = {"state_paths": ["$.status"], "order": [["queued"], ["done"]],
                "required": [], "until": {"$.status": "done"}, "interval_ms": 10, "timeout_ms": 50}
        case = workflow(step("poll", expect={"status": 200, "json_paths": {"$.status": "done"}},
                             capture={"id": {"path": "$.id", "type": "uuid"}}, poll=poll))
        values = iter([{"status": "queued"}, {"status": "done", "id": ID1}])
        result = run(case, lambda req: response(next(values)))
        self.assertEqual(result["issues"], [])
        self.assertEqual(result["variables"], {"id": ID1})
        self.assertEqual(len(result["responses"]), 1)

    def test_terminal_arriving_after_deadline_is_timeout(self):
        """终态在截止时间之后到达算超时。"""
        clock = FakeClock()
        poll = {"state_paths": ["$.status"], "order": [["done"]], "required": [],
                "until": {"$.status": "done"}, "interval_ms": 10, "timeout_ms": 50}
        def slow_sender(req):
            clock.sleep(.06)
            return response({"status": "done"})
        result = run(workflow(step("poll", poll=poll)), slow_sender, clock)
        self.assertIn("POLL_TIMEOUT", [issue.code for issue in result["issues"]])
        self.assertEqual(result["responses"], [])
