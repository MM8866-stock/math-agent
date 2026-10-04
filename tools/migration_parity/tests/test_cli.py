"""单用例 CLI：静态帮助、安全出口与自建回环工具闭环。"""

import contextlib
import hashlib
import json
import time
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.migration_parity.cli import main
from tools.migration_parity.format import canonical_bytes, load_suite
from tools.migration_parity.tests.support import case_document, environment_ticket, serve
from tools.migration_parity.model import HttpResponse, ToolError
from tools.migration_parity.runtime import read_active
from tools.migration_parity.tests.test_workflow import step, workflow
from tools.migration_parity.tests.test_http import SimpleHandler

ENTRY = Path(__file__).resolve().parents[1] / "parity.py"


class CLIShellTests(unittest.TestCase):
    """CLI 外壳：静态帮助、错误不泄露与无副作用。"""
    def invoke(self, arguments: list[str]) -> subprocess.CompletedProcess:
        """以子进程方式运行 CLI 并返回结果。"""
        return subprocess.run(
            [sys.executable, "-S", str(ENTRY), *arguments],
            cwd=tempfile.gettempdir(), capture_output=True, timeout=10,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )

    def test_help_works_directly_outside_repository(self) -> None:
        """在仓库外也能直接打印帮助。"""
        for arguments in (["--help"], ["record", "--help"], ["compare", "--help"], ["selfcheck", "--help"]):
            with self.subTest(arguments=arguments):
                result = self.invoke(arguments)
                self.assertEqual(result.returncode, 0, result.stderr.decode())
                self.assertIn(b"usage:", result.stdout)
                self.assertEqual(result.stderr, b"")

    def test_missing_required_arguments_are_explicit_tool_errors(self) -> None:
        """缺少必需参数时给出明确的工具错误。"""
        for name in ("record", "compare", "selfcheck"):
            with self.subTest(name=name):
                result = self.invoke([name])
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, b"")
                self.assertEqual(result.stderr, b'{"error":{"code":"INVALID_ARGUMENTS"}}\n')

    def test_argument_errors_never_echo_arbitrary_inputs(self) -> None:
        """参数错误绝不回显任意输入。"""
        secret = "synthetic-cli-do-not-print"
        for arguments in ([], [secret], ["--token", secret], ["record", "--unknown=" + secret], ["--he"]):
            with self.subTest(kind=arguments[:1]):
                result = self.invoke(arguments)
                self.assertEqual(result.returncode, 2)
                self.assertNotIn(secret.encode(), result.stdout + result.stderr)
                self.assertNotIn(b"Traceback", result.stderr)
                self.assertEqual(result.stderr, b'{"error":{"code":"INVALID_ARGUMENTS"}}\n')

    def test_help_and_dispatch_do_not_read_configuration_or_call_services(self) -> None:
        """help 与参数分发不读配置，也不调用服务。"""
        with patch("pathlib.Path.read_bytes", side_effect=AssertionError("file access")), \
             patch("pathlib.Path.read_text", side_effect=AssertionError("file access")), \
             patch("socket.create_connection", side_effect=AssertionError("network access")), \
             patch("subprocess.run", side_effect=AssertionError("child process")), \
             patch("os.getenv", side_effect=AssertionError("environment access")):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as caught:
                main(["--help"])
            self.assertEqual(caught.exception.code, 0)
            with contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(main(["record"]), 2)
            self.assertIn("INVALID_ARGUMENTS", errors.getvalue())

    def test_unexpected_internal_errors_are_not_printed(self) -> None:
        """未预期的内部异常不打印原文。"""
        with patch("argparse.ArgumentParser.parse_args", side_effect=RuntimeError("synthetic-secret")), \
             contextlib.redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(main(["record"]), 2)
        self.assertEqual(errors.getvalue(), '{"error":{"code":"INTERNAL_TOOL_ERROR"}}\n')


class CLIExecutionTests(unittest.TestCase):
    """CLI 执行闭环：录制、自检、比较与差异。"""
    def run_cli(self, args):
        """在重定向输出下调用 CLI 主函数。"""
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("tools.migration_parity.environment.verify_claim"), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = main(args)
        return code, stdout.getvalue(), stderr.getvalue()

    def prepare(self, root, origin, *, document=None, prepare_id="unit-run"):
        """准备用例文档与票据。"""
        document = document or case_document()
        cases = root / "cases.json"
        cases.write_bytes(canonical_bytes(document))
        case = load_suite(cases.read_bytes())["cases"][0]
        ticket, _ = environment_ticket(root, origin=origin, now=int(time.time()),
            case_sha256=hashlib.sha256(canonical_bytes(case)).hexdigest(), prepare_id=prepare_id)
        return ["--target", "python", "--case-id", "A-health-001", "--cases", str(cases),
                "--environment", str(ticket)], ticket

    def test_unattested_ticket_cannot_send_to_local_service(self):
        """未确认的票据不能向本地服务发起请求。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            arguments, ticket = self.prepare(root, origin)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = main(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 2)
            self.assertEqual(SimpleHandler.calls, 0)
            self.assertFalse(Path(str(ticket) + ".used").exists())

    def test_record_selfcheck_approved_compare_and_diff(self):
        """录制、自检、批准与比较的完整闭环。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            arguments, ticket = self.prepare(root, origin)
            out = root / "candidate"
            report = root / "record-report.json"
            code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(out), "--report", str(report)])
            self.assertEqual((code, stderr), (0, ""))
            self.assertEqual(json.loads(stdout)["status"], "PASS")
            self.assertFalse(json.loads(stdout)["claims_full_dual"])
            self.assertEqual(json.loads(report.read_text())["issue_count"], 0)
            baseline = out / "A-health-001.json"
            candidate_bytes = baseline.read_bytes()
            self.assertIsNone(json.loads(candidate_bytes)["approval"])
            self.assertTrue(Path(str(ticket) + ".used").exists())
            arguments, _ = self.prepare(root, origin, prepare_id="second")
            self.assertEqual(self.run_cli(["selfcheck", *arguments, "--baseline", str(out)])[0], 0)
            self.assertEqual(baseline.read_bytes(), candidate_bytes)
            arguments, ticket = self.prepare(root, origin, prepare_id="third")
            calls = SimpleHandler.calls
            self.assertEqual(self.run_cli(["compare", *arguments, "--baseline", str(out)])[0], 2)
            self.assertEqual(SimpleHandler.calls, calls)
            self.assertFalse(Path(str(ticket) + ".used").exists())
            approved = json.loads(candidate_bytes)
            approved.update(state="approved", approval={"reference": "synthetic-only",
                                                        "reviewed_at": "2026-09-28T00:00:00Z"})
            baseline.write_bytes(canonical_bytes(approved))
            self.assertEqual(self.run_cli(["compare", *arguments, "--baseline", str(out)])[0], 0)
            SimpleHandler.body = b'{"status":"wrong"}'
            arguments, _ = self.prepare(root, origin, prepare_id="fourth")
            code, stdout, _ = self.run_cli(["compare", *arguments, "--baseline", str(out)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(stdout)["status"], "DIFF")

    def test_invalid_binding_and_reused_ticket_make_no_request(self):
        """绑定不符或票据被复用时不发请求。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            arguments, ticket = self.prepare(root, origin)
            value = json.loads(ticket.read_text())
            value["fixture_sha256"] = "c" * 64
            ticket.write_bytes(canonical_bytes(value))
            self.assertEqual(self.run_cli(["record", *arguments, "--out", str(root / "bad")])[0], 2)
            self.assertEqual(SimpleHandler.calls, 0)
            self.assertFalse(Path(str(ticket) + ".used").exists())
            arguments, _ = self.prepare(root, origin)
            self.assertEqual(self.run_cli(["record", *arguments, "--out", str(root / "good")])[0], 0)
            self.assertEqual(self.run_cli(["record", *arguments, "--out", str(root / "again")])[0], 2)
            self.assertEqual(SimpleHandler.calls, 1)

    def test_assertion_and_secret_failures_never_create_candidate(self):
        """断言失败或密钥外泄时绝不生成候选。"""
        for body in (b'{"status":"wrong"}', b'{"status":"ok","api_key":"synthetic-secret"}'):
            with self.subTest(body_length=len(body)), tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
                SimpleHandler.reset()
                SimpleHandler.body = body
                root = Path(directory)
                arguments, _ = self.prepare(root, origin)
                report = root / "failed.json"
                code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(root / "candidate"),
                                                     "--report", str(report)])
                self.assertEqual(code, 1)
                self.assertFalse((root / "candidate").exists())
                self.assertNotIn("synthetic-secret", stdout + stderr + report.read_text())
                self.assertEqual(json.loads(report.read_text())["status"], "DIFF")

    def test_anonymous_does_not_require_secret_and_protected_does(self):
        """匿名用例不需要密钥，受保护用例必须有。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            document = case_document()
            document["cases"][0]["request"]["identity"] = "admin"
            arguments, ticket = self.prepare(root, origin, document=document)
            with patch.dict(os.environ, {}, clear=True):
                code, _, stderr = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 2)
            self.assertEqual(SimpleHandler.calls, 0)
            self.assertTrue(Path(str(ticket) + ".used").exists())
            self.assertNotIn("Traceback", stderr)
            arguments, _ = self.prepare(root, origin, document=document, prepare_id="with-secret")
            secret = "synthetic-shared-signing-secret-32bytes"
            with patch.dict(os.environ, {"PARITY_JWT_SECRET": secret}):
                code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(root / "signed")])
            self.assertEqual(code, 0)
            self.assertNotIn(secret, stdout + stderr)

    def test_report_truncates_display_not_failure_count(self):
        """报告只截断展示，不改变失败计数。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            document = case_document()
            document["cases"][0]["expect"] = {"status": 200,
                "assertions": [{"path": f"$.f{i}", "op": "exists"} for i in range(120)]}
            arguments, _ = self.prepare(root, origin, document=document)
            code, stdout, _ = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            report = json.loads(stdout)
            self.assertEqual(code, 1)
            self.assertEqual(report["issue_count"], 120)
            self.assertEqual(len(report["issues"]), 100)
            self.assertTrue(report["truncated"])

    def test_existing_output_is_rejected_before_ticket_or_http(self):
        """输出已存在时，在取票据或发请求之前就拒绝。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            arguments, ticket = self.prepare(root, origin)
            output = root / "existing"
            output.mkdir()
            code, _, _ = self.run_cli(["record", *arguments, "--out", str(output)])
            self.assertEqual(code, 2)
            self.assertEqual(SimpleHandler.calls, 0)
            self.assertFalse(Path(str(ticket) + ".used").exists())

    def test_unmatched_rule_cannot_create_candidate(self):
        """规则未命中时不能生成候选。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            document = case_document()
            document["cases"][0]["compare"]["ignore_paths"] = [
                {"path": "$.missing", "reason": "synthetic", "approval": "synthetic-only"}]
            arguments, _ = self.prepare(root, origin, document=document)
            code, stdout, _ = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 1)
            self.assertIn("RULE_NO_MATCH", stdout)
            self.assertFalse((root / "candidate").exists())

    def test_missing_execution_cannot_report_success(self):
        """缺少执行时不能报成功。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments, _ = self.prepare(root, "http://127.0.0.1:18000")
            with patch("tools.migration_parity.workflow.execute_case", return_value={
                    "issues": [], "responses": [], "observations": []}):
                code, stdout, _ = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 2)
            self.assertIn("INVALID_BUNDLE_STEPS", stdout)
            self.assertFalse((root / "candidate").exists())

    def test_transport_failure_is_error_and_does_not_release_ticket(self):
        """传输失败记为错误，且不释放票据。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments, ticket = self.prepare(root, "http://127.0.0.1:18000")
            with patch("tools.migration_parity.cli.send", side_effect=ToolError("HTTP_TIMEOUT")) as sender:
                code, stdout, _ = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
                self.assertEqual(code, 2)
                self.assertIn("HTTP_TIMEOUT", stdout)
                self.assertTrue(Path(str(ticket) + ".used").exists())
                self.assertEqual(self.run_cli(["record", *arguments, "--out", str(root / "again")])[0], 2)
                self.assertEqual(sender.call_count, 1)
            self.assertFalse((root / "candidate").exists())

    def test_intermediate_poll_secret_is_rejected_before_snapshot(self):
        """中间轮询出现密钥时，在快照之前就拒绝。"""
        SimpleHandler.reset()
        with tempfile.TemporaryDirectory() as directory, serve(SimpleHandler) as origin:
            root = Path(directory)
            document = case_document()
            document["cases"] = [workflow(step("poll", poll={
                "state_paths": ["$.status"], "order": [["queued"], ["done"]],
                "required": [], "until": {"$.status": "done"}, "interval_ms": 10, "timeout_ms": 100}))]
            SimpleHandler.body = b'{"status":"queued","password":"synthetic-poll-leak"}'
            arguments, _ = self.prepare(root, origin, document=document)
            report = root / "failed.json"
            code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(root / "candidate"),
                                                 "--report", str(report)])
            self.assertEqual(code, 1)
            self.assertIn("SECRET_EXPOSURE", stdout)
            self.assertNotIn("synthetic-poll-leak", stdout + stderr + report.read_text())
            self.assertEqual(SimpleHandler.calls, 1)
            self.assertFalse((root / "candidate").exists())

    def test_registered_token_echo_is_sanitized_in_ordinary_field(self):
        """已登记的 token 被回显到普通字段时会被脱敏。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            document = case_document()
            document["cases"][0]["request"]["identity"] = "admin"
            arguments, _ = self.prepare(root, "http://127.0.0.1:18000", document=document)
            captured = []

            def echo(origin, request, *, headers, **kwargs):
                captured.append(headers["Authorization"].split(" ", 1)[1])
                return HttpResponse(200, {"content-type": "application/json"},
                                    canonical_bytes({"status": "ok", "echo": captured[-1]}))

            with patch.dict(os.environ, {"PARITY_JWT_SECRET": "synthetic-signing-key-at-least-32-bytes"}), \
                 patch("tools.migration_parity.cli.send", side_effect=echo):
                code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 1)
            self.assertIn("SECRET_EXPOSURE", stdout)
            self.assertNotIn(captured[0], stdout + stderr)
            self.assertFalse((root / "candidate").exists())

    def test_anonymous_response_cannot_echo_configured_secret(self):
        """匿名响应也不能回显已配置的密钥。"""
        secret = "synthetic-anonymous-configured-key-32-bytes"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments, _ = self.prepare(root, "http://127.0.0.1:18000")
            reply = HttpResponse(200, {"content-type": "application/json"},
                                 canonical_bytes({"status": "ok", "echo": secret}))
            with patch.dict(os.environ, {"PARITY_JWT_SECRET": secret}), \
                 patch("tools.migration_parity.cli.send", return_value=reply):
                code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 1)
            self.assertNotIn(secret, stdout + stderr)
            self.assertFalse((root / "candidate").exists())

    def test_preflight_error_does_not_echo_unvalidated_case_id(self):
        """预检错误不回显未校验的用例 id。"""
        secret = "synthetic-preflight-configured-key-32bytes"
        for case_id in (secret, "invalid/" + secret, "invalid/unregistered-value"):
            with self.subTest(case_id_length=len(case_id)), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                report = root / "error.json"
                with patch.dict(os.environ, {"PARITY_JWT_SECRET": secret}):
                    code, stdout, stderr = self.run_cli([
                        "record", "--target", "python", "--case-id", case_id,
                        "--cases", str(root / "missing"), "--environment", str(root / "missing-env"),
                        "--out", str(root / "candidate"), "--report", str(report)])
                self.assertEqual(code, 2)
                output = stdout + stderr + report.read_text()
                self.assertNotIn(secret, output)
                self.assertNotIn(case_id, output)

    def test_json_scan_errors_never_fall_back_to_text_or_bytes(self):
        """JSON 扫描失败时不回退为文本或字节。"""
        for mode in ("text", "bytes"):
            for content_type in ("application/json", "application/problem+json; charset=utf-8"):
                for body in (b'{"password":"synthetic-json-leak","status":1,"status":1}',
                             b'{"password":"synthetic-json-leak",'):
                    with self.subTest(mode=mode, content_type=content_type, size=len(body)), \
                         tempfile.TemporaryDirectory() as directory:
                        root = Path(directory)
                        document = case_document()
                        document["cases"][0]["expect"] = {"status": 200}
                        document["cases"][0]["compare"]["mode"] = mode
                        arguments, _ = self.prepare(root, "http://127.0.0.1:18000", document=document)
                        with patch("tools.migration_parity.cli.send", return_value=HttpResponse(
                                200, {"content-type": content_type}, body)):
                            code, stdout, stderr = self.run_cli([
                                "record", *arguments, "--out", str(root / "candidate")])
                        self.assertEqual(code, 2)
                        self.assertIn("JSON_SCAN_FAILED", stdout)
                        self.assertNotIn("synthetic-json-leak", stdout + stderr)
                        self.assertFalse((root / "candidate").exists())

    def test_schema_valid_step_names_survive_record_and_selfcheck(self):
        """schema 允许的步骤名在录制与自检后保持不变。"""
        for name in ("create.paper", "读取试卷"):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                document = case_document()
                document["cases"] = [workflow(step(name))]
                arguments, _ = self.prepare(root, "http://127.0.0.1:18000", document=document)
                reply = HttpResponse(200, {"content-type": "application/json"}, b'{"status":"ok"}')
                out = root / "candidate"
                with patch("tools.migration_parity.cli.send", return_value=reply):
                    self.assertEqual(self.run_cli(["record", *arguments, "--out", str(out)])[0], 0)
                    arguments, _ = self.prepare(root, "http://127.0.0.1:18000", document=document, prepare_id="second")
                    self.assertEqual(self.run_cli(["selfcheck", *arguments, "--baseline", str(out)])[0], 0)
                self.assertEqual(json.loads((out / "A-health-001.json").read_text())["responses"][0]["step_id"], name)

    def test_error_preserves_completed_steps_and_poll_observations(self):
        """出错时保留已完成的步骤与轮询观察。"""
        for failure in (ToolError("HTTP_DEADLINE"), RuntimeError("synthetic-internal-error")):
            with self.subTest(failure_type=type(failure).__name__), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                document = case_document()
                poll = {"state_paths": ["$.status"], "order": [["done"]], "required": [["done"]],
                        "until": {"$.status": "done"}, "interval_ms": 10, "timeout_ms": 1000}
                document["cases"] = [workflow(step("first", poll=poll), step("second"))]
                arguments, _ = self.prepare(root, "http://127.0.0.1:18000", document=document)
                reply = HttpResponse(200, {"content-type": "application/json"}, b'{"status":"done"}')
                with patch("tools.migration_parity.cli.send", side_effect=[reply, failure]):
                    code, stdout, stderr = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
                report = json.loads(stdout)
                self.assertEqual(code, 2)
                self.assertEqual(report["status"], "ERROR")
                self.assertEqual(report["completed_steps"], 1)
                self.assertEqual(report["observations"][0]["state"], ["done"])
                self.assertEqual(report["observations"][0]["step_id"], "first")
                self.assertNotIn("synthetic-internal-error", stdout + stderr)
                self.assertFalse((root / "candidate").exists())

    def test_cli_success_and_failure_release_active_but_not_used(self):
        """成功与失败都释放 active，但不撤销 .used。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            arguments, ticket = self.prepare(root, "http://127.0.0.1:18000")
            reply = HttpResponse(200, {"content-type": "application/json"}, b'{"status":"ok"}')
            with patch("tools.migration_parity.cli.send", return_value=reply):
                code, _, _ = self.run_cli(["record", *arguments, "--out", str(root / "candidate")])
            self.assertEqual(code, 0)
            self.assertIsNone(read_active(root))
            self.assertTrue(Path(str(ticket) + ".used").exists())
            self.assertTrue((root / "unit-run.completed.json").exists())
            arguments, ticket = self.prepare(root, "http://127.0.0.1:18000", prepare_id="failed")
            with patch("tools.migration_parity.cli.send", side_effect=ToolError("HTTP_DEADLINE")):
                code, _, _ = self.run_cli(["record", *arguments, "--out", str(root / "again")])
            self.assertEqual(code, 2)
            self.assertIsNone(read_active(root))
            self.assertTrue(Path(str(ticket) + ".used").exists())
            self.assertTrue((root / "failed.completed.json").exists())
