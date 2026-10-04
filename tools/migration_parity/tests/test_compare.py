"""仅使用内存响应验证业务断言与精确差异，不访问业务服务。"""

import copy
import hashlib
import unittest
from decimal import Decimal, localcontext

from tools.migration_parity.compare import check_expect, compare_snapshot, select_path, snapshot
from tools.migration_parity.model import HttpResponse, ToolError


RULES = {"mode": "json", "header_names": ["content-type"],
         "ignore_paths": [], "allow_extra_paths": []}


def json_snapshot(value):
    """构造 JSON 快照。"""
    return {"status": 200, "headers": {"content-type": "application/json"},
            "body": {"kind": "json", "value": value}}


def rule(path, **extra):
    """构造一条比较规则。"""
    return {"path": path, "reason": "单测例外", "approval": "synthetic-unit-rule", **extra}


class PathTests(unittest.TestCase):
    """路径语法解析的回归。"""
    def test_root_fields_indexes_and_wildcards(self):
        """根、字段、下标与通配路径都能解析。"""
        value = {"items": [{"x": None}, {"x": 2}, {}]}
        self.assertEqual(select_path(value, "$"), [("$", value)])
        self.assertEqual(select_path(value, "$.items[*].x"),
                         [("$.items[0].x", None), ("$.items[1].x", 2)])
        self.assertEqual(select_path(value, "$.items[1].x"), [("$.items[1].x", 2)])
        for path in ("$.missing", "$.items[4]", "$.items.x", "$.items[0].x[0]"):
            self.assertEqual(select_path(value, path), [])

    def test_unsupported_syntax_is_rejected(self):
        """不支持的路径语法被拒绝。"""
        for path in ("", "x", "$..x", "$[-1]", "$[01]", "$['x']", "$.*", "$[?x]", "$\n"):
            with self.subTest(path=path), self.assertRaises(ToolError):
                select_path({}, path)


class CompareTests(unittest.TestCase):
    """快照比较的回归。"""
    def compare(self, left, right, rules=None, target="java"):
        """用给定规则比较两份快照。"""
        return compare_snapshot(json_snapshot(left), json_snapshot(right), rules or RULES, target)

    def test_semantic_differences(self):
        """语义差异会被识别。"""
        pairs = [({}, {"x": None}), ({"x": True}, {"x": 1}),
                 ({"x": 1}, {"x": "1"}), ([1, 2], [2, 1]),
                 ({"stem": "a\n b"}, {"stem": "a b"}),
                 ({"latex": r"\frac{ a }{b}"}, {"latex": r"\frac{a}{b}"}),
                 ({"cost": Decimal("0.10000000000000000001")},
                  {"cost": Decimal("0.10000000000000000002")})]
        for left, right in pairs:
            with self.subTest(left=left):
                self.assertTrue(self.compare(left, right))
        self.assertEqual(self.compare({"n": 1}, {"n": Decimal("1.0")}), [])

    def test_sorted_paths_missing_projection_and_array_length(self):
        """排序路径、缺失投影与数组长度差异。"""
        issues = self.compare({"z": None, "a": [1, 2]}, {"a": [1], "b": None})
        self.assertEqual([i.code for i in issues], ["ARRAY_LENGTH", "FIELD_EXTRA", "FIELD_MISSING"])
        self.assertEqual([i.path for i in issues], ["$.body.value.a", "$.body.value.b", "$.body.value.z"])
        self.assertEqual(issues[1].expected, {"missing": True})
        self.assertIsNone(issues[1].actual)
        self.assertEqual(issues[2].actual, {"missing": True})

    def test_ignore_keeps_presence_type_and_container_shape(self):
        """ignore 仍保留存在性、类型与容器形状。"""
        rules = dict(RULES, ignore_paths=[rule("$.updated_at")])
        self.assertEqual(self.compare({"updated_at": "a"}, {"updated_at": "b"}, rules), [])
        for value in ({}, {"updated_at": None}, {"updated_at": 7}):
            self.assertTrue(self.compare({"updated_at": "a"}, value, rules))
        rules = dict(RULES, ignore_paths=[rule("$.x")])
        self.assertEqual(self.compare({"x": {"a": 1}}, {"x": {"a": 2}}, rules), [])
        self.assertTrue(self.compare({"x": {"a": 1}}, {"x": {"a": True}}, rules))
        self.assertTrue(self.compare({"x": {"a": 1}}, {"x": {}}, rules))
        self.assertTrue(self.compare({"x": [1]}, {"x": [1, 2]}, rules))

    def test_status_headers_and_error_code_remain_visible(self):
        """状态、头部与错误码始终可见。"""
        left = json_snapshot({"error": {"code": "A"}})
        right = json_snapshot({"error": {"code": "B"}})
        right["status"] = 403
        right["headers"]["content-type"] = "text/plain"
        issues = compare_snapshot(left, right, RULES, "java")
        self.assertEqual({i.path for i in issues},
                         {"$.status", "$.headers.content-type", "$.body.value.error.code"})

    def test_all_differences_are_returned_without_display_truncation(self):
        """返回全部差异，不做展示截断。"""
        self.assertEqual(len(self.compare(list(range(150)), [-1] * 150)), 150)

    def test_does_not_mutate_inputs(self):
        """比较不修改入参。"""
        left, right, rules = json_snapshot({"x": 1}), json_snapshot({"x": 2}), copy.deepcopy(RULES)
        before = copy.deepcopy((left, right, rules))
        compare_snapshot(left, right, rules, "java")
        self.assertEqual((left, right, rules), before)


class ExpectTests(unittest.TestCase):
    """期望断言执行的回归。"""
    def response(self, value):
        """构造一条响应。"""
        from tools.migration_parity.format import canonical_bytes
        return HttpResponse(200, {"Content-Type": "application/json"}, canonical_bytes(value))

    def test_status_headers_and_bytes_independent_of_json(self):
        """状态、头部与字节的校验独立于 JSON。"""
        response = HttpResponse(201, {"Content-Type": "application/pdf"}, b"%PDF-invalid-json")
        expect = {"status": 201, "headers": {"CONTENT-TYPE": "application/pdf"},
                  "bytes_length": len(response.body),
                  "bytes_sha256": hashlib.sha256(response.body).hexdigest()}
        self.assertEqual(check_expect(response, expect, {}), [])
        bad = dict(expect, status=200, headers={"content-type": "text/plain", "x-required": "yes"},
                   bytes_length=1, bytes_sha256="0" * 64)
        issues = check_expect(response, bad, {})
        self.assertEqual(len(issues), 5)
        self.assertTrue(all(i.code == "ASSERTION_FAILED" for i in issues))

    def test_json_paths_and_all_assertion_operations(self):
        """JSON 路径与全部断言操作。"""
        value = {"id": "00000000-0000-0000-0000-000000000001", "time": "2026-01-01T00:00:00Z",
                 "n": Decimal("1.0"), "items": [1, 2], "nil": None}
        expect = {"status": 200, "json_paths": {"$.nil": None}, "assertions": [
            {"path": "$.id", "op": "uuid"}, {"path": "$.time", "op": "iso8601"},
            {"path": "$.nil", "op": "exists"}, {"path": "$.missing", "op": "absent"},
            {"path": "$.items", "op": "length", "value": 2},
            {"path": "$.n", "op": "eq", "value": 1},
            {"path": "$.n", "op": "type", "value": "integer"},
            {"path": "$.items[*]", "op": "type", "value": "number"},
            {"path": "$.id", "op": "eq_var", "value": "saved_id"},
        ]}
        self.assertEqual(check_expect(self.response(value), expect, {"saved_id": value["id"]}), [])

    def test_missing_null_and_strict_equality_in_assertions(self):
        """断言中的缺失、null 与严格相等。"""
        response = self.response({"x": None, "n": True, "arr": [1, False]})
        expect = {"status": 200, "json_paths": {"$.missing": None, "$.n": 1}, "assertions": [
            {"path": "$.x", "op": "absent"},
            {"path": "$.missing", "op": "eq", "value": None},
            {"path": "$.arr[*]", "op": "eq", "value": 1},
            {"path": "$.n", "op": "type", "value": "integer"},
        ]}
        issues = check_expect(response, expect, {})
        self.assertEqual(len(issues), 6)
        self.assertTrue(all(i.code == "ASSERTION_FAILED" for i in issues))
        self.assertEqual(issues[0].actual, {"missing": True})

    def test_invalid_uuid_calendar_and_timezone_fail(self):
        """非法 UUID、日历与时间区失败。"""
        for op, values in (("uuid", ["garbage", 1, None, "z" * 36]),
                           ("iso8601", ["2026-02-30T00:00:00Z", "2026-01-01", "2026-01-01T00:00:00",
                                        "2026-01-01T00:00:00.1234567Z", "2026-01-01T00:00:00+24:00", None])):
            for value in values:
                with self.subTest(op=op, value=value):
                    self.assertTrue(check_expect(self.response(value),
                        {"status": 200, "assertions": [{"path": "$", "op": op}]}, {}))

    def test_undefined_variable_is_tool_error_even_without_path_match(self):
        """未定义变量即使路径未命中也是工具错误。"""
        with self.assertRaises(ToolError) as caught:
            check_expect(self.response({}), {"status": 200, "assertions": [
                {"path": "$.missing", "op": "eq_var", "value": "missing_var"}]}, {})
        self.assertEqual(caught.exception.code, "UNDEFINED_VARIABLE")

    def test_assertions_are_not_bypassed_by_ignore_or_status_only(self):
        """ignore 或 status_only 不会绕过断言。"""
        response = self.response({"error": {"code": "wrong"}})
        expected = {"status": 200, "json_paths": {"$.error.code": "expected"}}
        for rules in (dict(RULES, ignore_paths=[rule("$.error.code")]), dict(RULES, mode="status_only")):
            candidate = snapshot(response, rules)
            self.assertEqual(compare_snapshot(candidate, candidate, rules, "python"), [])
            self.assertTrue(check_expect(response, expected, {}))

    def test_unknown_assertion_and_invalid_json_are_rejected(self):
        """未知断言与非法 JSON 被拒绝。"""
        for expect in ({"status": 200, "assertions": [{"path": "$", "op": "unknown"}]},
                       {"status": 200, "json_paths": {"$..x": 1}}):
            with self.assertRaises(ToolError):
                check_expect(self.response({}), expect, {})
        with self.assertRaises(ToolError):
            check_expect(HttpResponse(200, {}, b"not-json"), {"status": 200, "json_paths": {"$": 1}}, {})


class SnapshotTests(unittest.TestCase):
    """快照构造的回归。"""
    def test_json_uses_strict_decimal_and_preserves_fields(self):
        """JSON 快照使用严格十进制并保留字段。"""
        response = HttpResponse(200, {"Content-Type": "application/json", "x-unselected": "value"},
                                b'{"n":0.10000000000000000001,"x":null}')
        result = snapshot(response, dict(RULES, ignore_paths=[rule("$.x")]))
        self.assertEqual(result["body"]["value"], {"n": Decimal("0.10000000000000000001"), "x": None})
        self.assertEqual(result["headers"], {"content-type": "application/json"})

    def test_bytes_text_and_mime_are_checked(self):
        """bytes、文本与 MIME 都会被校验。"""
        for mode, mime, first, second in (("bytes", "application/pdf", b"ab", b"ac"),
                                         ("text", "text/plain", b"a\n b", b"a b")):
            rules = dict(RULES, mode=mode)
            left = snapshot(HttpResponse(200, {"content-type": mime}, first), rules)
            right = snapshot(HttpResponse(200, {"content-type": mime}, second), rules)
            self.assertTrue(compare_snapshot(left, right, rules, "python"))
            if mode == "bytes":
                self.assertEqual(left["body"]["value"], {"length": 2, "sha256": hashlib.sha256(first).hexdigest()})
        with self.assertRaises(ToolError):
            snapshot(HttpResponse(200, {}, b"\xff"), dict(RULES, mode="text"))

    def test_status_only_does_not_parse_body_but_checks_mime(self):
        """status_only 不解析响应体，但仍校验 MIME。"""
        rules = dict(RULES, mode="status_only")
        left = snapshot(HttpResponse(401, {"content-type": "application/json"}, b"\xff"), rules)
        right = snapshot(HttpResponse(401, {"content-type": "text/plain"}, b"arbitrary"), rules)
        self.assertEqual(left["body"], {"kind": "status_only", "value": None})
        self.assertTrue(compare_snapshot(left, right, rules, "java"))

    def test_invalid_modes_headers_and_snapshots_are_not_silently_accepted(self):
        """非法的模式、头部与快照不会被静默接受。"""
        for rules in (dict(RULES, mode="unknown"), dict(RULES, header_names=["x-only"]),
                      dict(RULES, header_names=["content-type", "Content-Type"]),
                      dict(RULES, unknown=True)):
            with self.subTest(rules=rules), self.assertRaises(ToolError):
                snapshot(HttpResponse(200, {}, b"{}"), rules)
        with self.assertRaises(ToolError):
            snapshot(HttpResponse(200, {"X": "a", "x": "b"}, b"{}"), RULES)
        for bad in ({}, dict(json_snapshot({}), body={"kind": "bytes", "value": None})):
            with self.assertRaises(ToolError):
                compare_snapshot(json_snapshot({}), bad, RULES, "java")


class RuleTests(unittest.TestCase):
    """比较规则语义的回归。"""
    def compare(self, left, right, rules, target="java"):
        """用给定规则比较两份快照。"""
        return compare_snapshot(json_snapshot(left), json_snapshot(right), rules, target)

    def test_extra_only_on_approved_side_and_only_new_object_fields(self):
        """extra 只允许出现在批准侧，且仅限新增对象字段。"""
        rules = dict(RULES, allow_extra_paths=[rule("$.extra", side="java", exit_condition="测试结束")])
        self.assertEqual(self.compare({}, {"extra": {"child": 1}}, rules), [])
        self.assertTrue(self.compare({}, {"extra": 1}, rules, "python"))
        self.assertTrue(self.compare({"extra": 1}, {}, rules))
        self.assertTrue(self.compare({"extra": 1}, {"extra": 2}, rules))
        rules = dict(RULES, allow_extra_paths=[rule("$[1]", side="both", exit_condition="测试结束")])
        self.assertTrue(self.compare([1], [1, 2], rules))
        rules = dict(RULES, allow_extra_paths=[rule("$.extra", side="both", exit_condition="测试结束")])
        self.assertEqual(self.compare({}, {"extra": 1}, rules, "python"), [])

    def test_wildcard_extra_does_not_allow_undeclared_siblings(self):
        """通配 extra 不允许未声明的兄弟字段。"""
        rules = dict(RULES, allow_extra_paths=[rule("$.items[*].extra", side="java", exit_condition="测试结束")])
        self.assertEqual(self.compare({"items": [{}, {}]}, {"items": [{"extra": 1}, {"extra": 2}]}, rules), [])
        self.assertTrue(self.compare({"items": [{}]}, {"items": [{"extra": 1, "other": 2}]}, rules))

    def test_time_normalization_is_path_specific_without_mutation(self):
        """时间归一化只作用于指定路径且不改动入参。"""
        rules = dict(RULES, time_paths=[rule("$.time")])
        left = {"time": "2026-01-01T00:00:00.123456Z"}
        right = {"time": "2026-01-01T08:00:00.123456+08:00"}
        before = copy.deepcopy((left, right))
        self.assertEqual(self.compare(left, right, rules), [])
        self.assertTrue(self.compare(left, right, RULES))
        self.assertTrue(self.compare(left, {"time": "2026-01-01T00:00:00.123457Z"}, rules))
        self.assertEqual((left, right), before)

    def test_invalid_time_is_never_normalized_even_when_identical(self):
        """非法时间即使两侧相同也不归一化。"""
        rules = dict(RULES, time_paths=[rule("$.time")])
        for value in ("2026-01-01T00:00:00.1234567Z", "2026-02-30T00:00:00Z",
                      "2026-01-01T00:00:00", "2026-01-01T00:00:00+00:60", None, 123):
            with self.subTest(value=value), self.assertRaises(ToolError):
                self.compare({"time": value}, {"time": value}, rules)

    def test_decimal_tolerance_has_exact_inclusive_boundary_and_local_context(self):
        """十进制容差边界含端点且作用域局部。"""
        rules = dict(RULES, numeric_tolerances=[rule("$.n", absolute="0.00000000000000000001")])
        left = {"n": Decimal("1" + "0" * 90 + ".00000000000000000001")}
        edge = {"n": Decimal("1" + "0" * 90 + ".00000000000000000002")}
        outside = {"n": Decimal("1" + "0" * 90 + ".00000000000000000003")}
        with localcontext() as context:
            context.prec = 6
            self.assertEqual(self.compare(left, edge, rules), [])
            self.assertTrue(self.compare(left, outside, rules))
            self.assertEqual(context.prec, 6)
        self.assertTrue(self.compare({"n": 1}, {"n": True}, rules))
        with self.assertRaises(ToolError):
            self.compare({"n": "1"}, {"n": "1"}, rules)

    def test_invalid_tolerances_and_modes_are_rejected(self):
        """非法容差与模式被拒绝。"""
        for absolute in ("-1", "NaN", "Infinity", "1e2", "1\n", "0." + "0" * 129, 1):
            with self.subTest(absolute=absolute), self.assertRaises(ToolError):
                self.compare({"n": 1}, {"n": 1}, dict(RULES, numeric_tolerances=[rule("$.n", absolute=absolute)]))
        with self.assertRaises(ToolError):
            snapshot(HttpResponse(200, {}, b"text"), dict(RULES, mode="text", ignore_paths=[rule("$")]))

    def test_conflicting_and_ancestor_rules_rejected_including_wildcards(self):
        """冲突与祖先规则（含通配）被拒绝。"""
        configurations = [
            dict(RULES, ignore_paths=[rule("$.x"), rule("$.x")]),
            dict(RULES, ignore_paths=[rule("$.x")], time_paths=[rule("$.x")]),
            dict(RULES, ignore_paths=[rule("$.x")], numeric_tolerances=[rule("$.x.n", absolute="1")]),
            dict(RULES, ignore_paths=[rule("$.items[*].x"), rule("$.items[0].x")]),
            dict(RULES, allow_extra_paths=[rule("$.x", side="java", exit_condition="测试结束")],
                 ignore_paths=[rule("$.x.child")]),
        ]
        for rules in configurations:
            with self.subTest(rules=rules), self.assertRaises(ToolError) as caught:
                self.compare({}, {}, rules)
            self.assertEqual(caught.exception.code, "CONFLICTING_RULES")

    def test_no_match_is_a_failure_not_silent_success(self):
        """规则未命中是失败，而非静默成功。"""
        for name, entry in (("ignore_paths", rule("$.missing")), ("time_paths", rule("$.missing")),
                            ("numeric_tolerances", rule("$.missing", absolute="0")),
                            ("allow_extra_paths", rule("$.missing", side="both", exit_condition="测试结束"))):
            issues = self.compare({}, {}, dict(RULES, **{name: [entry]}))
            self.assertIn("RULE_NO_MATCH", [issue.code for issue in issues])

    def test_rule_counts_are_recorded_but_never_trusted_for_comparison(self):
        """规则命中数只记录，不参与比较判定。"""
        rules = dict(RULES, ignore_paths=[rule("$.items[*].x")])
        result = snapshot(HttpResponse(200, {"content-type": "application/json"},
                                       b'{"items":[{"x":1},{"x":2}]}'), rules)
        self.assertEqual(result["rule_hits"]["ignore_paths"], [{"path": "$.items[*].x", "matches": 2}])
        other = copy.deepcopy(result)
        other["rule_hits"] = {"ignore_paths": [{"path": "$.items[*].x", "matches": 999}]}
        self.assertEqual(compare_snapshot(result, other, rules, "java"), [])
        empty = json_snapshot({})
        empty["rule_hits"] = other["rule_hits"]
        self.assertTrue(compare_snapshot(empty, empty, rules, "java"))

    def test_alias_cannot_be_applied_without_capture_verification(self):
        """未经捕获验证不得应用别名。"""
        rules = dict(RULES, alias_paths=[{"path": "$.id", "variable": "paper_id"}])
        with self.assertRaises(ToolError) as caught:
            self.compare({"id": "a"}, {"id": "b"}, rules)
        self.assertEqual(caught.exception.code, "ALIAS_NOT_APPLIED")

    def test_path_tokens_do_not_confuse_literal_keys_with_nested_fields(self):
        """路径记号不把字面键与嵌套字段混淆。"""
        rules = dict(RULES, ignore_paths=[rule("$.x.y")])
        self.assertTrue(self.compare({"x.y": 1}, {"x.y": 2}, rules))
        self.assertEqual(select_path({"*": 1}, "$[*]"), [])
        rules = dict(RULES, ignore_paths=[rule("$[*]")])
        self.assertTrue(self.compare({"*": 1}, {"*": 2}, rules))

    def test_selected_headers_are_case_insensitive_and_cannot_both_be_missing(self):
        """选定的头部大小写不敏感，且不能两侧都缺失。"""
        left, right = json_snapshot({}), json_snapshot({})
        right["headers"] = {"Content-Type": "application/json", "x-not-selected": "ignored"}
        self.assertEqual(compare_snapshot(left, right, RULES, "java"), [])
        left["headers"], right["headers"] = {}, {}
        self.assertTrue(compare_snapshot(left, right, RULES, "java"))
