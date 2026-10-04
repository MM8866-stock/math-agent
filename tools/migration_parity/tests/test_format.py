"""严格格式的公开接口测试；不导入后端或第三方 schema 库。"""

import copy
import json
import subprocess
import sys
import unittest
from dataclasses import asdict
from decimal import Decimal, localcontext
from pathlib import Path

from tools.migration_parity.format import (
    canonical_bytes, load_suite, loads_strict, normalize_case, validate_schema,
)
from tools.migration_parity.model import HttpResponse, Issue, Limits, ToolError
from tools.migration_parity.tests.support import case_document


class ModelTests(unittest.TestCase):
    """公共值类型与 ToolError 的回归。"""
    def test_public_fields_and_defaults(self) -> None:
        """公共字段与默认值符合契约。"""
        self.assertEqual(
            asdict(Limits()),
            {"timeout_s": 10.0, "max_request_bytes": 8388608, "max_response_bytes": 8388608},
        )
        self.assertEqual(
            asdict(HttpResponse(200, {"content-type": "text/plain"}, b"ok")),
            {"status": 200, "headers": {"content-type": "text/plain"}, "body": b"ok"},
        )
        self.assertEqual(
            asdict(Issue("DIFF", "$.value")),
            {"code": "DIFF", "path": "$.value", "expected": None, "actual": None},
        )

    def test_tool_error_carries_only_a_stable_code(self) -> None:
        """ToolError 只携带稳定代码，不含原文。"""
        error = ToolError("INVALID_JSON")
        self.assertEqual(error.code, "INVALID_JSON")
        self.assertEqual(str(error), "INVALID_JSON")
        unsafe = ToolError("untrusted/path?token=synthetic-do-not-print")
        self.assertEqual(unsafe.code, "INVALID_TOOL_ERROR")
        self.assertNotIn("synthetic", repr(unsafe))


class StrictJSONTests(unittest.TestCase):
    """严格 JSON 编解码的回归。"""
    def test_exact_decimals_and_canonical_key_order(self) -> None:
        """十进制精确且键顺序规范。"""
        value = loads_strict(b'{"z":true,"a":0.10000000000000000001,"n":null}')
        self.assertEqual(value["a"], Decimal("0.10000000000000000001"))
        self.assertEqual(
            canonical_bytes(value), b'{"a":0.10000000000000000001,"n":null,"z":true}'
        )
        self.assertEqual(loads_strict(canonical_bytes(value)), value)
        self.assertIs(type(loads_strict(b"123")), int)

    def test_canonical_numeric_output_does_not_use_decimal_context(self) -> None:
        """规范数值输出不依赖 decimal 上下文。"""
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(
                canonical_bytes(Decimal("123456789.12345678900")), b"123456789.123456789"
            )
        self.assertEqual(canonical_bytes([Decimal("1.000"), Decimal("-0"), 0.5]), b"[1,0,0.5]")
        large = loads_strict(b"1234567890123456789012345678901234567890123456789012345678901234567890e64")
        self.assertEqual(loads_strict(canonical_bytes(large)), large)

    def test_duplicate_and_nonfinite_numbers_are_rejected(self) -> None:
        """重复键与非有限数被拒绝。"""
        for raw in (b'{"n":1,"n":2}', b'{"nested":{"n":1,"n":2}}', b'{"a":1,"\\u0061":2}'):
            with self.subTest(raw=raw), self.assertRaisesRegex(ToolError, "^DUPLICATE_JSON_KEY$"):
                loads_strict(raw)
        for raw in (b"NaN", b"Infinity", b"-Infinity"):
            with self.subTest(raw=raw), self.assertRaisesRegex(ToolError, "^NONFINITE_JSON_NUMBER$"):
                loads_strict(raw)

    def test_number_limits_apply_to_decode_and_encode(self) -> None:
        """数值上下限在编解码两侧都生效。"""
        for raw in (b"9" * 129, b"1e999999", b"1e65", b"1.2e65", b"1e-65", b"0." + b"1" * 65):
            with self.subTest(raw=raw), self.assertRaisesRegex(ToolError, "^JSON_NUMBER_LIMIT$"):
                loads_strict(raw)
        for value in (10**128, Decimal("1e65"), Decimal("1e-65")):
            with self.subTest(value=value), self.assertRaisesRegex(ToolError, "^JSON_NUMBER_LIMIT$"):
                canonical_bytes(value)
        for value in (float("nan"), float("inf"), Decimal("NaN"), Decimal("Infinity")):
            with self.subTest(value=value), self.assertRaises(ToolError):
                canonical_bytes(value)
        self.assertEqual(loads_strict(b"9" * 128), int("9" * 128))
        self.assertEqual(loads_strict(b"1e64"), Decimal("1e64"))
        self.assertEqual(loads_strict(b"1e-64"), Decimal("1e-64"))

    def test_utf8_and_strings_remain_exact(self) -> None:
        """UTF-8 与字符串保持原样。"""
        value = {"题干": "  $\\frac{1}{2}$\n ", "emoji": "😀"}
        self.assertEqual(loads_strict(canonical_bytes(value)), value)
        for raw in (b"\xff", b"\xff\xfe{\x00}\x00", b"\xef\xbb\xbf{}", b'"\\ud800"'):
            with self.subTest(raw=raw), self.assertRaises(ToolError):
                loads_strict(raw)
        with self.assertRaises(ToolError):
            canonical_bytes("\udfff")

    def test_size_limit_is_checked_in_both_directions(self) -> None:
        """大小上限在编解码两侧都检查。"""
        size = 4 * 1024 * 1024
        self.assertEqual(loads_strict(b" " * (size - 1) + b"0"), 0)
        with self.assertRaisesRegex(ToolError, "^JSON_SIZE_LIMIT$"):
            loads_strict(b" " * size + b"0")
        with self.assertRaisesRegex(ToolError, "^JSON_SIZE_LIMIT$"):
            canonical_bytes("x" * size)

    def test_container_depth_is_bounded_before_json_recursion(self) -> None:
        """容器深度在 JSON 递归之前就有界。"""
        accepted = b"[" * 64 + b"0" + b"]" * 64
        self.assertEqual(canonical_bytes(loads_strict(accepted)), accepted)
        for depth in (65, 2000):
            with self.subTest(depth=depth), self.assertRaisesRegex(ToolError, "^JSON_DEPTH_LIMIT$"):
                loads_strict(b"[" * depth + b"0" + b"]" * depth)
        value = 0
        for _ in range(65):
            value = [value]
        with self.assertRaisesRegex(ToolError, "^JSON_DEPTH_LIMIT$"):
            canonical_bytes(value)
        self.assertEqual(loads_strict(b'"[\\\"{]"'), '["{]')

    def test_invalid_json_and_non_json_objects_fail_without_echo(self) -> None:
        """非法 JSON 与不可序列化对象失败且不回显。"""
        secret = "synthetic-format-secret"
        for raw in (b"", b"{} {}", b"[1,]", b"01", b'{"secret":"' + secret.encode()):
            with self.subTest(raw=raw), self.assertRaises(ToolError) as caught:
                loads_strict(raw)
            self.assertNotIn(secret, str(caught.exception))
        for value in ({1: "bad-key"}, b"binary", object()):
            with self.subTest(kind=type(value)), self.assertRaises(ToolError):
                canonical_bytes(value)


class SchemaValidatorTests(unittest.TestCase):
    """schema 校验器的回归。"""
    def test_supported_keywords_and_local_reference(self) -> None:
        """支持的关键字与本地引用生效。"""
        schema = {
            "$defs": {"name": {"type": "string", "minLength": 2, "pattern": "^[a-z]+$"}},
            "type": "object", "required": ["name", "values"], "additionalProperties": False,
            "properties": {
                "name": {"$ref": "#/$defs/name"},
                "values": {"type": "array", "minItems": 1, "items": {
                    "type": "integer", "minimum": 1, "maximum": 3,
                }},
            },
        }
        self.assertIsNone(validate_schema({"name": "ok", "values": [1, 3]}, schema))
        for value in ({"name": "a", "values": [1]}, {"name": "NO", "values": [1]},
                      {"name": "ok", "values": []}, {"name": "ok", "values": [4]},
                      {"name": "ok"}, {"name": "ok", "values": [1], "extra": None}):
            with self.subTest(value=value), self.assertRaises(ToolError):
                validate_schema(value, schema)

    def test_boolean_is_not_an_integer_or_numeric_const(self) -> None:
        """布尔不算整数或数值常量。"""
        for schema in ({"type": "integer"}, {"type": "number"}, {"const": 1}, {"enum": [1]}):
            with self.subTest(schema=schema), self.assertRaises(ToolError):
                validate_schema(True, schema)
        validate_schema(Decimal("1.0"), {"type": "integer"})
        validate_schema(None, {"type": ["string", "null"]})
        with self.assertRaises(ToolError):
            validate_schema(Decimal("1.1"), {"type": "integer"})

    def test_oneof_requires_exactly_one_match(self) -> None:
        """oneOf 要求恰好一个分支匹配。"""
        schema = {"oneOf": [{"type": "integer"}, {"type": "string"}]}
        validate_schema(1, schema)
        validate_schema("a", schema)
        for value, candidate in ((True, schema), (1, {"oneOf": [{}, {"type": "integer"}]})):
            with self.subTest(value=value), self.assertRaises(ToolError):
                validate_schema(value, candidate)

    def test_schema_configuration_is_checked_even_for_unused_branches(self) -> None:
        """未走到的分支也要校验 schema 配置。"""
        invalid = [
            {"unknownKeyword": True}, {"type": "unrecognised"}, {"minimum": True},
            {"properties": {"unused": {"format": "uuid"}}},
            {"oneOf": [{"type": "string"}, {"format": "email"}]},
            {"$defs": {"unused": {"pattern": "["}}},
            {"$ref": "https://invalid.example/schema.json"},
            {"$ref": "#/$defs/missing"},
            {"$defs": {"loop": {"$ref": "#/$defs/loop"}}},
            {"required": [1]}, {"minLength": -1}, {"items": []},
        ]
        for schema in invalid:
            with self.subTest(schema=schema), self.assertRaises(ToolError):
                validate_schema("ok", schema)


class SuiteFormatTests(unittest.TestCase):
    """套件格式解析与闭包校验的回归。"""
    def load(self, document: dict) -> dict:
        """加载并校验套件文档。"""
        return load_suite(json.dumps(document, ensure_ascii=False).encode("utf-8"))

    def workflow(self) -> dict:
        """构造一个工作流文档。"""
        case = case_document()["cases"][0]
        step = {key: case.pop(key) for key in ("request", "expect", "compare")}
        step["step_id"] = "before"
        step["capture"] = {"paper": {"path": "$.id", "type": "uuid"}}
        follow = copy.deepcopy(step)
        follow["step_id"] = "read"
        follow.pop("capture")
        follow["request"]["path"] = "/api/v1/papers/${paper}"
        follow["request"]["body"] = {"json": {"id": {"$var": "paper"}}}
        follow["expect"]["assertions"] = [{"path": "$.id", "op": "eq_var", "value": "paper"}]
        follow["compare"]["alias_paths"] = [{"path": "$.id", "variable": "paper"}]
        case["steps"] = [step, follow]
        document = case_document()
        document["cases"] = [case]
        return document

    def test_short_format_becomes_an_independent_single_step(self) -> None:
        """短格式会展开为独立的单步。"""
        document = case_document()
        before = copy.deepcopy(document)
        result = self.load(document)
        self.assertEqual(result["dependency_profile"], "none-v1")
        normalized = normalize_case(document["cases"][0])
        self.assertEqual(normalized, result["cases"][0])
        self.assertEqual(normalized["steps"][0]["step_id"], "request")
        self.assertNotIn("request", normalized)
        normalized["steps"][0]["request"]["headers"]["Accept"] = "text/plain"
        self.assertEqual(document, before)

    def test_unknown_control_fields_and_bool_status_are_rejected(self) -> None:
        """未知控制字段与布尔状态码被拒绝。"""
        paths = [(), ("cases", 0), ("cases", 0, "request"),
                 ("cases", 0, "expect"), ("cases", 0, "compare")]
        for path in paths:
            document = case_document()
            value = document
            for key in path:
                value = value[key]
            value["silently_ignore_me"] = True
            with self.subTest(path=path), self.assertRaises(ToolError):
                self.load(document)
        for status in (True, False, 99, 600, "200"):
            document = case_document()
            document["cases"][0]["expect"]["status"] = status
            with self.subTest(status=status), self.assertRaises(ToolError):
                self.load(document)

    def test_arbitrary_business_json_is_not_a_control_object(self) -> None:
        """任意业务 JSON 不会被当作控制对象。"""
        document = case_document()
        body = {"silently_ignore_me": None, "nested": [True, {"mode": "business", "step_id": 2}]}
        document["cases"][0]["request"]["body"] = {"json": body}
        self.assertEqual(self.load(document)["cases"][0]["steps"][0]["request"]["body"]["json"], body)

    def test_body_encodings_are_mutually_exclusive_and_multipart_is_closed(self) -> None:
        """请求体编码互斥，multipart 字段闭合。"""
        bodies = [
            {"form": {"text": "hello", "items": ["a", "b"]}},
            {"multipart": {"fields": {"text": "hello"}, "files": [
                {"field": "file", "path": "fixed.pdf", "filename": "sample.pdf", "content_type": "application/pdf"}
            ]}},
        ]
        for body in bodies:
            document = case_document()
            document["cases"][0]["request"]["body"] = body
            self.load(document)
        for body in ({}, {"json": None, "form": {}}, {"multipart": {"fields": {}, "files": [], "x": 1}},
                     {"multipart": {"fields": {}, "files": [{"field": "f", "path": "../escape", "filename": "a", "content_type": "a"}]}}):
            document = case_document()
            document["cases"][0]["request"]["body"] = body
            with self.subTest(body=body), self.assertRaises(ToolError):
                self.load(document)

    def test_duplicate_ids_and_short_long_mixture_are_rejected(self) -> None:
        """重复 id 与短长格式混用被拒绝。"""
        document = case_document()
        document["cases"].append(copy.deepcopy(document["cases"][0]))
        with self.assertRaises(ToolError):
            self.load(document)
        document = self.workflow()
        document["cases"][0]["steps"][1]["step_id"] = "before"
        with self.assertRaises(ToolError):
            self.load(document)
        document = self.workflow()
        document["cases"][0]["request"] = {}
        with self.assertRaises(ToolError):
            self.load(document)

    def test_paths_and_credentials_fail_before_execution(self) -> None:
        """越界路径与凭据在执行前就失败。"""
        for path in ("https://invalid.example/api/v1/health", "//invalid.example/api/v1", "/api/v10",
                     "/api/v1/../elsewhere", "/api/v1/%2e%2e/elsewhere", "/api/v1/health?token=x",
                     "/api/v1/health#fragment", "/api/v1/health\n", "/api/v1/\\evil"):
            document = case_document()
            document["cases"][0]["request"]["path"] = path
            with self.subTest(path=path), self.assertRaises(ToolError):
                self.load(document)
        document = case_document()
        document["cases"][0]["request"]["headers"]["Authorization"] = "synthetic"
        with self.assertRaises(ToolError):
            self.load(document)

    def test_path_rules_and_assertion_arity_are_checked(self) -> None:
        """路径规则与断言参数个数会被校验。"""
        for path in ("$..secret", "$.items[?(@.id)]", "$.items[-1]", "$.items[0:2]"):
            document = case_document()
            document["cases"][0]["expect"]["json_paths"] = {path: 1}
            with self.subTest(path=path), self.assertRaises(ToolError):
                self.load(document)
        for assertion in ({"path": "$", "op": "eq"}, {"path": "$", "op": "exists", "value": 1},
                          {"path": "$", "op": "type", "value": "int"}, {"path": "$", "op": "length", "value": True}):
            document = case_document()
            document["cases"][0]["expect"]["assertions"] = [assertion]
            with self.subTest(assertion=assertion), self.assertRaises(ToolError):
                self.load(document)

    def test_variables_must_be_valid_defined_and_not_recaptured(self) -> None:
        """变量必须合法、已定义且不被重复捕获。"""
        self.load(self.workflow())
        for mutation in ("undefined", "duplicate", "invalid_name", "partial_segment", "mixed_reference"):
            document = self.workflow()
            first, second = document["cases"][0]["steps"]
            if mutation == "undefined":
                first.pop("capture")
            elif mutation == "duplicate":
                second["capture"] = copy.deepcopy(first["capture"])
            elif mutation == "invalid_name":
                first["capture"] = {"bad-name": {"path": "$.id", "type": "uuid"}}
            elif mutation == "partial_segment":
                second["request"]["path"] = "/api/v1/papers/prefix-${paper}"
            else:
                second["request"]["body"] = {"json": {"$var": "paper", "extra": True}}
            with self.subTest(mutation=mutation), self.assertRaises(ToolError):
                self.load(document)

    def test_poll_configuration_is_bounded_and_internally_consistent(self) -> None:
        """轮询配置有界且内部一致。"""
        document = self.workflow()
        step = document["cases"][0]["steps"][0]
        step["poll"] = {"state_paths": ["$.status"], "order": [["queued"], ["review"], ["done"]],
                        "required": [["review"]], "until": {"$.status": "done"}, "interval_ms": 10, "timeout_ms": 120000}
        self.load(document)
        for key, value in (("interval_ms", 9), ("timeout_ms", 120001), ("timeout_ms", 5),
                           ("required", [["missing"]]), ("order", [["queued", "extra"]]),
                           ("until", {}), ("state_paths", ["$.status", "$.status"])):
            broken = copy.deepcopy(document)
            broken["cases"][0]["steps"][0]["poll"][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ToolError):
                self.load(broken)

    def test_comparison_rules_are_closed_and_mode_specific(self) -> None:
        """比较规则闭合且与模式匹配。"""
        document = case_document()
        rules = document["cases"][0]["compare"]
        rules["numeric_tolerances"] = [{"path": "$.distance", "absolute": "0.001", "reason": "固定模型误差", "approval": "待基线审阅"}]
        rules["time_paths"] = [{"path": "$.created_at", "reason": "时区表示", "approval": "待基线审阅"}]
        self.load(document)
        for mutation in ("negative_tolerance", "missing_approval", "wrong_mode", "missing_content_type"):
            broken = copy.deepcopy(document)
            rules = broken["cases"][0]["compare"]
            if mutation == "negative_tolerance":
                rules["numeric_tolerances"][0]["absolute"] = "-1"
            elif mutation == "missing_approval":
                rules["time_paths"][0].pop("approval")
            elif mutation == "wrong_mode":
                rules["mode"] = "bytes"
            else:
                rules["header_names"] = ["etag"]
            with self.subTest(mutation=mutation), self.assertRaises(ToolError):
                self.load(broken)


class SchemaArtifactTests(unittest.TestCase):
    """schema 产物与提交文件的一致性回归。"""
    def test_emitted_schema_matches_the_committed_artifact_byte_for_byte(self) -> None:
        """导出的 schema 与提交产物逐字节一致。"""
        root = Path(__file__).resolve().parents[3]
        result = subprocess.run(
            [sys.executable, "-S", "-m", "tools.migration_parity.format", "--emit-schema"],
            cwd=root, capture_output=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertEqual(result.stderr, b"")
        schema = root / "tools/migration_parity/case.schema.json"
        self.assertEqual(result.stdout, schema.read_bytes())
        validate_schema(case_document(), loads_strict(result.stdout))


class FormatReviewRegressionTests(unittest.TestCase):
    """格式评审回归。"""
    def test_equivalent_large_decimals_have_identical_canonical_bytes(self) -> None:
        """等价的大十进制数具有相同的规范字节。"""
        first = loads_strict(("1" * 70 + "e64").encode())
        second = loads_strict(("1" * 70 + "0e63").encode())
        self.assertEqual(first, second)
        with localcontext() as context:
            context.prec = 3
            self.assertEqual(canonical_bytes(first), canonical_bytes(second))
        self.assertEqual(loads_strict(canonical_bytes(first)), first)

    def test_poll_required_and_duplicate_states_use_exact_numeric_equality(self) -> None:
        """轮询 required 与重复状态使用精确的数值相等判断。"""
        first = loads_strict(("1" * 70 + "e64").encode())
        second = loads_strict(("1" * 70 + "0e63").encode())
        document = case_document()
        document["cases"] = [normalize_case(document["cases"][0])]
        poll = {"state_paths": ["$.state"], "order": [[first]], "required": [[second]],
                "until": {"$.state": first}, "interval_ms": 10, "timeout_ms": 100}
        document["cases"][0]["steps"][0]["poll"] = poll
        load_suite(canonical_bytes(document))
        poll["order"] = [[first], [second]]
        poll["required"] = []
        with self.assertRaisesRegex(ToolError, "^DUPLICATE_POLL_STATE$"):
            load_suite(canonical_bytes(document))
        poll["order"] = [[True], [1]]
        poll["until"] = {"$.state": 1}
        load_suite(canonical_bytes(document))

    def test_digest_and_tolerance_require_the_true_end_of_string(self) -> None:
        """摘要与容差匹配必须到达字符串真正的结尾。"""
        document = case_document()
        case = document["cases"][0]
        case["expect"]["bytes_sha256"] = "a" * 64
        case["compare"]["numeric_tolerances"] = [{
            "path": "$.distance", "absolute": "0.001", "reason": "固定误差", "approval": "待审阅",
        }]
        load_suite(canonical_bytes(document))
        for suffix in ("\n", "\r\n", " ", "x"):
            for field in ("digest", "tolerance"):
                broken = copy.deepcopy(document)
                if field == "digest":
                    broken["cases"][0]["expect"]["bytes_sha256"] += suffix
                else:
                    broken["cases"][0]["compare"]["numeric_tolerances"][0]["absolute"] += suffix
                with self.subTest(field=field, suffix=repr(suffix)), self.assertRaises(ToolError):
                    load_suite(canonical_bytes(broken))
