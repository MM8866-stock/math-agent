"""隔离编排公共 CLI 安全边界：所有 Docker 调用均由内存替身承担。"""
import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.migration_parity import evidence, suite
from tools.migration_parity.cli import exit_code
from tools.migration_parity.environment import assert_owned, compose_argv, main, verify_claim
from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError
from tools.migration_parity.records import compare_bundle
from tools.migration_parity.suite import _core_report, summarize
from tools.migration_parity.test_java_contract import CLASSES, reports
from tools.migration_parity.tests.support import environment_ticket


class OwnershipTests(unittest.TestCase):
    """资源归属必须同时带两个标签且 ID 完整。"""
    def test_both_labels_and_complete_ids_required(self):
        """两个归属标签与完整资源 ID 缺一不可，多余资源也拒绝。"""
        state = {"project": "mathagent-parity-0123456789ab", "environment_id": "unit-env",
                 "resource_ids": {"container": ["abc"], "network": [], "volume": []}}
        owned = {"kind": "container", "id": "abc", "labels": {
            "com.docker.compose.project": state["project"],
            "io.mathagent.parity.environment": state["environment_id"]}}
        assert_owned(state, [owned])
        for labels in (dict(owned["labels"], **{"com.docker.compose.project": "math-agent"}),
                       dict(owned["labels"], **{"io.mathagent.parity.environment": "other"})):
            with self.assertRaises(ToolError):
                assert_owned(state, [dict(owned, labels=labels)])
        with self.assertRaises(ToolError):
            assert_owned(state, [])
        with self.assertRaises(ToolError):
            assert_owned(state, [owned, dict(owned, id="extra")])
        with self.assertRaises(ToolError):
            assert_owned(dict(state, project="math-agent"), [owned])

    def test_compose_argv_has_fixed_project_and_file(self):
        """compose 命令固定 project/directory/env-file 与 compose 文件。"""
        state = {"project": "mathagent-parity-0123456789ab", "repo_root": "/repo",
                 "env_file": "/scratch/runtime.env", "compose_file": "/repo/tools/migration_parity/compose.parity.yml"}
        self.assertEqual(compose_argv(state, "down", "--volumes"),
                         ["docker", "compose", "--project-name", state["project"],
                          "--project-directory", "/repo", "--env-file", state["env_file"],
                          "--file", state["compose_file"], "down", "--volumes"])


class LifecycleTests(unittest.TestCase):
    """runtime 生命周期的安全边界回归。"""
    def setUp(self):
        """在临时 scratch 内准备 runtime 路径与伪造的 Docker 端点。"""
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.scratch = Path(self.tmp.name)
        self.runtime = self.scratch / "run"
        self.env = patch.dict(os.environ, {"PI_SCRATCH_DIR": str(self.scratch),
                                           "DOCKER_HOST": "unix:///tmp/parity-fake.sock"}, clear=True)
        self.env.start()
        self.addCleanup(self.env.stop)

    def call(self, command, *args):
        """在重定向输出下调用公共 CLI，返回退出码。"""
        with contextlib.redirect_stdout(__import__("io").StringIO()), contextlib.redirect_stderr(__import__("io").StringIO()):
            return main([command, "--runtime", str(self.runtime), *args])

    def test_init_private_files_and_reject_reuse(self):
        """init 生成 0700 目录与 0600 私有文件，重复 init 被拒。"""
        self.assertEqual(self.call("init"), 0)
        state = json.loads((self.runtime / "state.json").read_text())
        self.assertRegex(state["project"], r"^mathagent-parity-[a-f0-9]{12}$")
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.runtime / "runtime.env").stat().st_mode & 0o777, 0o600)
        self.assertNotIn("JWT_SECRET", json.dumps(state))
        self.assertEqual(self.call("init"), 2)

    def test_init_requires_explicit_docker_endpoint(self):
        """未显式给出 DOCKER_HOST 或设置了 DOCKER_CONTEXT 时拒绝 init。"""
        with patch.dict(os.environ, {"DOCKER_HOST": ""}):
            self.assertEqual(self.call("init"), 2)
        self.assertFalse(self.runtime.exists())
        with patch.dict(os.environ, {"DOCKER_CONTEXT": "other"}):
            self.assertEqual(self.call("init"), 2)
        self.assertFalse(self.runtime.exists())

    def test_init_rejects_outside_scratch_and_symlink(self):
        """runtime 路径必须在 scratch 内，且不得是符号链接。"""
        self.assertEqual(self.call("init", "--unused"), 2)
        with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(self.scratch / "missing")}):
            self.assertEqual(self.call("init"), 2)
        (self.scratch / "run").symlink_to(self.scratch)
        self.assertEqual(self.call("init"), 2)

    def test_java_rejected_before_any_docker_or_reset(self):
        """java 目标在公共 CLI 中被拒，且不触发任何 Docker 调用。"""
        self.assertEqual(self.call("init"), 0)
        with patch("tools.migration_parity.environment.subprocess.run", side_effect=AssertionError("docker called")):
            self.assertEqual(self.call("prepare-case", "--target", "java", "--cases", "unused", "--case-id", "A-health-001"), 2)
        self.assertFalse((self.runtime / "current-prepare.json").exists())
    def test_tampered_env_state_and_busy_lock_prevent_docker(self):
        """锁被占用或 env/state 被篡改时，destroy 不触碰 Docker。"""
        from tools.migration_parity.runtime import runtime_lock

        self.assertEqual(self.call("init"), 0)
        with runtime_lock(self.runtime), patch("tools.migration_parity.environment.subprocess.run",
                                              side_effect=AssertionError("docker called")):
            self.assertEqual(self.call("destroy"), 2)
        env_file = self.runtime / "runtime.env"
        env_file.write_text(env_file.read_text() + "PARITY_EXTRA=unsafe\n")
        with patch("tools.migration_parity.environment.subprocess.run", side_effect=AssertionError("docker called")):
            self.assertEqual(self.call("destroy"), 2)
        state = json.loads((self.runtime / "state.json").read_text())
        state["project"] = "math-agent"
        (self.runtime / "state.json").write_text(json.dumps(state))
        with patch("tools.migration_parity.environment.subprocess.run", side_effect=AssertionError("docker called")):
            self.assertEqual(self.call("destroy"), 2)
    def test_unimplemented_fixture_and_dependency_refuse_before_docker(self):
        """未实现的夹具或依赖 profile 在碰 Docker 之前就拒绝。"""
        from tools.migration_parity.tests.support import case_document

        self.assertEqual(self.call("init"), 0)
        from tools.migration_parity.runtime import write_control
        state = json.loads((self.runtime / "state.json").read_text())
        state["image_id"] = "sha256:" + "e" * 64
        write_control(self.runtime, "state.json", state)
        for change in ({"fixture_set": "unimplemented-v2"}, {"dependency_profile": "external-v1"}):
            document = case_document()
            document.update(change)
            cases = self.scratch / "cases.json"
            cases.write_text(json.dumps(document))
            with patch("tools.migration_parity.environment.subprocess.run", side_effect=AssertionError("docker called")):
                self.assertEqual(self.call("prepare-case", "--target", "python", "--cases", str(cases),
                                           "--case-id", "A-health-001"), 2)
            self.assertFalse((self.runtime / "current-prepare.json").exists())

    def test_mocked_reset_ticket_and_foreign_resource_rejection(self):
        """用内存替身验证重置顺序、票据读回与外来资源拒绝。"""
        from tools.migration_parity.evidence import inspect_environment
        from tools.migration_parity.tests.support import case_document

        cases = self.scratch / "cases.json"
        cases.write_text(json.dumps(case_document()))
        self.assertEqual(self.call("init"), 0)
        docker = FakeDocker(self.runtime)
        with patch("tools.migration_parity.environment.subprocess.run", side_effect=docker.run):
            self.assertEqual(self.call("build"), 0)
            args = ("--target", "python", "--cases", str(cases), "--case-id", "A-health-001")
            self.assertEqual(self.call("prepare-case", *args), 0)
            self.assertEqual(docker.commands[:6], [
                ("build", "api"), ("up", "-d", "--wait", "db", "redis"),
                ("run", "--rm", "--no-deps", "migrate"),
                ("run", "--rm", "--no-deps", "seed"),
                ("up", "-d", "--no-deps", "api"),
                ("up", "-d", "--wait", "--no-deps", "api")])
            current = json.loads((self.runtime / "current-prepare.json").read_text())["prepare_id"]
            ticket = self.runtime / f"{current}-environment.json"
            actual, evidence = inspect_environment(ticket)
            self.assertEqual(actual["fixture_sha256"], "a" * 64)
            self.assertEqual(evidence["readback"], {"files": ["observed"]})
            verify_claim(ticket, actual)
            copied = self.scratch / "copy"
            copied.mkdir(mode=0o700)
            for name in (ticket.name, actual["evidence_file"], "current-prepare.json",
                         ".parity-runtime.json", "state.json", "runtime.env"):
                (copied / name).write_bytes((self.runtime / name).read_bytes())
            with self.assertRaises(ToolError):
                verify_claim(copied / ticket.name, actual)
            self.assertFalse((self.runtime / ".active").exists())
            self.assertEqual(docker.commands.count(("down", "--volumes")), 0)
            self.assertEqual(self.call("prepare-case", *args), 0)
            self.assertEqual(docker.commands.count(("down", "--volumes")), 1)
            with self.assertRaises(ToolError):
                inspect_environment(ticket)
            # 状态已记录但网络被篡改标签，不可再 down/stop。
            docker.bad_label = True
            count = len(docker.commands)
            self.assertEqual(self.call("destroy"), 2)
            self.assertEqual(len(docker.commands), count)

    def test_active_and_failed_seed_never_publish_ticket(self):
        """seed 失败或存在 active 时绝不发布票据。"""
        from tools.migration_parity.runtime import write_control
        from tools.migration_parity.tests.support import case_document

        cases = self.scratch / "cases.json"
        cases.write_text(json.dumps(case_document()))
        self.assertEqual(self.call("init"), 0)
        docker = FakeDocker(self.runtime)
        args = ("--target", "python", "--cases", str(cases), "--case-id", "A-health-001")
        with patch("tools.migration_parity.environment.subprocess.run", side_effect=docker.run):
            self.assertEqual(self.call("build"), 0)
            docker.fail_seed = True
            self.assertEqual(self.call("prepare-case", *args), 2)
            self.assertFalse((self.runtime / "current-prepare.json").exists())
            self.assertFalse(list(self.runtime.glob("*-environment.json")))
            docker.fail_seed = False
            self.assertEqual(self.call("prepare-case", *args), 0)
            current = json.loads((self.runtime / "current-prepare.json").read_text())["prepare_id"]
            write_control(self.runtime, ".active", {"schema_version": 1, "prepare_id": current,
                          "ticket_file": f"{current}-environment.json", "pid": 1234, "start_id": "known"})
            count = len(docker.commands)
            self.assertEqual(self.call("prepare-case", *args), 2)
            self.assertEqual(self.call("destroy"), 2)
            self.assertEqual(len(docker.commands), count)
            with patch("tools.migration_parity.environment.active_process_alive", return_value=True):
                self.assertEqual(self.call("abandon-case", "--prepare-id", current, "--confirm-abandon"), 2)
            self.assertEqual(len(docker.commands), count)
            with patch("tools.migration_parity.environment.active_process_alive", return_value=False):
                self.assertEqual(self.call("abandon-case", "--prepare-id", current, "--confirm-abandon"), 0)
            self.assertFalse((self.runtime / ".active").exists())
            self.assertFalse((self.runtime / "current-prepare.json").exists())
            self.assertTrue((self.runtime / f"{current}.abandoned.json").exists())
            self.assertIn(("stop", "api"), docker.commands)
            self.assertEqual(self.call("destroy"), 0)
            self.assertIn(("down", "--volumes"), docker.commands)
            self.assertTrue((self.runtime / f"{current}-environment.json").exists())
            state = json.loads((self.runtime / "state.json").read_text())
            self.assertEqual(state["resource_ids"], {"container": [], "network": [], "volume": []})

    def test_partial_down_failure_records_survivors_for_retry(self):
        """部分 down 失败时把幸存资源记入 state，便于重试。"""
        from tools.migration_parity.tests.support import case_document

        cases = self.scratch / "cases.json"
        cases.write_text(json.dumps(case_document()))
        self.assertEqual(self.call("init"), 0)
        docker = FakeDocker(self.runtime)
        args = ("--target", "python", "--cases", str(cases), "--case-id", "A-health-001")
        with patch("tools.migration_parity.environment.subprocess.run", side_effect=docker.run):
            self.assertEqual(self.call("build"), 0)
            self.assertEqual(self.call("prepare-case", *args), 0)
            docker.partial_down = True
            self.assertEqual(self.call("destroy"), 2)
            state = json.loads((self.runtime / "state.json").read_text())
            self.assertNotIn("api", state["resource_ids"]["container"])
            self.assertEqual(self.call("destroy"), 0)
            self.assertEqual(json.loads((self.runtime / "state.json").read_text())["resource_ids"],
                             {"container": [], "network": [], "volume": []})
            self.assertEqual(self.call("prepare-case", *args), 0)
            docker.partial_down = True
            self.assertEqual(self.call("prepare-case", *args), 2)
            self.assertFalse((self.runtime / "current-prepare.json").exists())
            self.assertNotIn("api", json.loads((self.runtime / "state.json").read_text())["resource_ids"]["container"])
            self.assertEqual(self.call("prepare-case", *args), 0)



class Stage1SummaryTests(unittest.TestCase):
    """S1-06.3：Test/IT 计数、身份与例外汇总只认真实证据，不靠两端结果相同。"""

    RPC_ARGS = ["-Ppostgres-it,rpc-it", "-Dit.test=PythonCapabilitiesIT,RpcAuthIT", "verify"]
    RPC_CLASSES = {"PythonCapabilitiesIT": CLASSES["PythonCapabilitiesIT"][0],
                   "RpcAuthIT": CLASSES["RpcAuthIT"][0]}

    @staticmethod
    def _suite_xml(qualified, count):
        cases = "".join(f'<testcase name="case{index}" classname="{qualified}"/>' for index in range(count))
        return (f'<testsuite name="{qualified}" tests="{count}" failures="0" errors="0" skipped="0">'
                f"{cases}</testsuite>")

    def test_it_summary_needs_every_report_exact_counts_and_zero_skip(self):
        """IT 汇总要求每份报告齐全、用例数精确且零跳过。"""
        self.assertEqual(sum(CLASSES[name][1] for name in self.RPC_CLASSES), 38)
        self.assertEqual(sum(CLASSES[name][1] for name in ("PaperMappingIT", "RequestContractIT",
                                                           "PaperQueriesIT")), 39)
        valid = {name: self._suite_xml(qualified, CLASSES[name][1])
                 for name, qualified in self.RPC_CLASSES.items()}
        auth = self.RPC_CLASSES["RpcAuthIT"]

        def write(root, drop=None, replace=None, stale=False):
            for name, qualified in self.RPC_CLASSES.items():
                if name == drop:
                    continue
                (root / f"TEST-{qualified}.xml").write_text((replace or {}).get(name, valid[name]),
                                                            encoding="utf-8")
            if stale:
                (root / "TEST-stale.xml").write_text(valid["RpcAuthIT"], encoding="utf-8")

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root)
            counts = reports(root, self.RPC_ARGS, 0)
            self.assertEqual({name: counts[name]["tests"] for name in counts},
                             {self.RPC_CLASSES["PythonCapabilitiesIT"]: 28, auth: 10})
            self.assertEqual(sum(counts[name]["tests"] for name in counts), 38)
            self.assertTrue(all(counts[name][key] == 0 for name in counts
                                for key in ("failures", "errors", "skipped")))
        for label, prepare in (
            ("missing_report", lambda target: write(target, drop="RpcAuthIT")),
            ("zero_count", lambda target: write(target, replace={
                "RpcAuthIT": valid["RpcAuthIT"].replace('tests="10"', 'tests="0"')})),
            ("skipped_counter", lambda target: write(target, replace={
                "RpcAuthIT": valid["RpcAuthIT"].replace('skipped="0"', 'skipped="1"')})),
            ("skipped_element", lambda target: write(target, replace={"RpcAuthIT": valid["RpcAuthIT"].replace(
                f'<testcase name="case0" classname="{auth}"/>',
                f'<testcase name="case0" classname="{auth}"><skipped/></testcase>')})),
            ("failure_element", lambda target: write(target, replace={
                "RpcAuthIT": valid["RpcAuthIT"].replace("/></testsuite>",
                                                        "><failure/></testcase></testsuite>")})),
            ("forged_total", lambda target: write(target, replace={
                "RpcAuthIT": valid["RpcAuthIT"].replace(f'<testcase name="case9" classname="{auth}"/>', "")})),
            ("stale_report", lambda target: write(target, stale=True)),
        ):
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                prepare(Path(directory))
                with self.assertRaises(ToolError):
                    reports(Path(directory), self.RPC_ARGS, 0)

    def test_fake_java_identity_and_wrong_target_are_refused_before_business(self):
        """伪造的 java 身份或错误目标在业务断言之前就拒绝。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path, expected = environment_ticket(root)
            ticket = json.loads(path.read_text())
            self.assertEqual(evidence._ticket(evidence.read_document(path)), ticket)
            java_build = dict(ticket["build"], kind="java-api", jar_sha256="c" * 64, source_sha256="d" * 64)
            for label, change in (("wrong_build", dict(target="java")),
                                  ("wrong_role", dict(target="java", build=java_build,
                                                      roles=dict(ticket["roles"], api="python")))):
                forged = root / f"{label}-environment.json"
                forged.write_text(json.dumps(dict(ticket, **change)), encoding="utf-8")
                with self.subTest(label=label), self.assertRaises(ToolError):
                    evidence.inspect_environment(forged)
            # Python 票据冒充 Java 目标：报告在计入阶段汇总前就被拒。
            report = {"mode": "record", "scope": "single-case", "target": "java", "case_id": "A-health-001",
                      "status": "PASS", "capability_ids": ["health"], "claims_full_dual": False,
                      "issues": [], "issue_count": 0, "fingerprints": expected, "environment": ticket}
            with self.assertRaises(ToolError):
                _core_report(report, path, "java", "A-health-001", ["health"], "synthetic-secret")
            # 错误 target 的 claim 在发业务前被拒，也不消耗票据。
            with self.assertRaises(ToolError) as error:
                evidence.claim_environment(path, target="java", case_id="A-health-001",
                                           expected=expected, now=1000)
            self.assertEqual(error.exception.code, "ENVIRONMENT_BINDING_MISMATCH")
            self.assertFalse((root / (path.name + ".used")).exists())
            self.assertFalse((root / ".active").exists())

    def test_wrong_stage_target_is_refused_before_any_prepare(self):
        """stage1 目标与 scope 不符时，在任何 prepare 之前就拒绝。"""
        requests = Path(__file__).resolve().parents[1] / "requests"
        scopes = json.loads((requests / "scopes.json").read_bytes())
        self.assertEqual(scopes["stage1-read-v1"]["targets"], ["python"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            local = root / "requests"
            local.mkdir()
            (local / "stage1-read.json").write_bytes((requests / "stage1-read.json").read_bytes())
            (local / "scopes.json").write_bytes(canonical_bytes(
                {"stage1-read-v1": dict(scopes["stage1-read-v1"], targets=["python", "java"])}))
            runtime, out = root / "runtime", root / "out"
            runtime.mkdir()
            with patch("tools.migration_parity.suite.REQUESTS", local), \
                 patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
                 patch("tools.migration_parity.suite.environment._state", return_value={"image_id": "image"}), \
                 patch("tools.migration_parity.suite.subprocess.run", side_effect=AssertionError("prepare")):
                errors = io.StringIO()
                with contextlib.redirect_stderr(errors):
                    code = suite.main(["record", "--runtime", str(runtime), "--scope", "stage1-read-v1",
                                       "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertIn("TARGET_NOT_AVAILABLE", errors.getvalue())
            self.assertFalse(out.exists())

    def test_stage_summary_is_not_proved_by_two_identical_sides(self):
        """双端只跑一侧时不算通过，也不能声称覆盖完整双端。"""
        scope = json.loads((Path(__file__).resolve().parents[1] / "requests/scopes.json").read_bytes())["stage1-rpc-v1"]
        dual = dict(scope, targets=["python", "java"])
        capabilities = sorted(scope["required_capabilities"])
        passed = [{"target": target, "case_id": case_id, "status": "PASS", "capability_ids": capabilities}
                  for target in dual["targets"] for case_id in dual["case_ids"]]
        summary, code = summarize(dual, passed)
        self.assertEqual(code, 0)
        self.assertIs(summary["claims_full_dual"], False)
        for dropped in ("java", "python"):
            summary, code = summarize(dual, [item for item in passed if item["target"] != dropped])
            with self.subTest(dropped=dropped):
                self.assertEqual(code, 2)
                self.assertEqual(sorted(item["case_id"] for item in summary["missing"]),
                                 sorted(dual["case_ids"]))
        self.assertEqual(summarize(dual, [dict(item, status="DIFF") for item in passed])[1], 1)
        # 例外规则零命中本身即差异；命中的忽略规则才允许豁免。
        def bundle_with(path):
            return {"format_version": 1, "case_id": "R-import-list-001", "source_target": "python",
                    "state": "approved",
                    "approval": {"reference": "unit", "reviewed_at": "2026-10-03T00:00:00+00:00"},
                    "fingerprints": {"contract_revision": "unit", "fixture_set": "unit",
                                     "dependency_profile": "none-v1", "schema_heads": ["unit-head"],
                                     "case_sha256": "a" * 64, "fixture_sha256": "b" * 64},
                    "responses": [{"step_id": "request",
                                   "snapshot": {"status": 200, "headers": {"content-type": "application/json"},
                                                "body": {"kind": "json", "value": {"total": 1}}}}],
                    "applied_rules": [{"step_id": "request", "compare": {
                        "mode": "json", "header_names": ["content-type"], "allow_extra_paths": [],
                        "ignore_paths": [{"path": path, "reason": "unit", "approval": "unit"}]}}],
                    "limitations": []}

        def actual_of(baseline):
            value = json.loads(json.dumps(baseline))
            value.update(state="candidate", approval=None)
            return value

        matched = bundle_with("$.total")
        self.assertEqual(compare_bundle(matched, actual_of(matched), "python"), [])
        missed = bundle_with("$.absent")
        self.assertEqual([issue.code for issue in compare_bundle(missed, actual_of(missed), "python")],
                         ["RULE_NO_MATCH"])
        self.assertEqual(exit_code(["DIFF"]), 1)


class FakeDocker:
    """只模拟 Docker 协议里的 ID/双标签/顺序；绝不连接 daemon。"""
    def __init__(self, runtime):
        self.state = json.loads((runtime / "state.json").read_text())
        self.resources = {kind: {} for kind in ("container", "network", "volume")}
        self.commands = []
        self.bad_label = False
        self.fail_seed = False
        self.partial_down = False

    def run(self, argv, **kwargs):
        """内存替身：拦截 docker/git 调用、记录命令并拒绝危险参数。"""
        self._safe(argv, kwargs)
        if argv[0] == "git":
            return self._result("f" * 40 + "\n")
        if argv[:3] == ["docker", "image", "inspect"]:
            return self._result(json.dumps([{"Id": "sha256:" + "e" * 64}]))
        if argv[1] == "compose":
            args = tuple(argv[argv.index("--file") + 2:])
            self.commands.append(args)
            if args[:2] == ("down", "--volumes"):
                if self.partial_down:
                    self.partial_down = False
                    self.resources["container"].pop("api", None)
                    return self._result("", 1)
                self.resources = {kind: {} for kind in self.resources}
            elif args[:3] == ("up", "-d", "--wait") and "db" in args:
                for service in ("db", "redis"):
                    self.resources["container"][service] = self._item("container", service)
                self.resources["network"]["networkid"] = self._item("network", "networkid")
                for name in ("db_data", "redis_data", "storage_data"):
                    self.resources["volume"][name] = self._item("volume", name)
            elif args[:3] == ("up", "-d", "--no-deps") or args[:4] == ("up", "-d", "--wait", "--no-deps"):
                self.resources["container"]["api"] = self._item("container", "api")
            elif args[:4] == ("run", "--rm", "--no-deps", "seed") and self.fail_seed:
                return self._result("", 1)
            elif args[:4] == ("run", "--rm", "--no-deps", "seed") and args[-1] == "readback":
                return self._result(json.dumps({"schema_heads": ["unit-head"],
                                               "fixture_sha256": "a" * 64,
                                               "readback": {"files": ["observed"]}}))
            elif args[:3] == ("exec", "-T", "redis"):
                return self._result("0\n")
            return self._result("")
        if argv[:2] == ["docker", "exec"]:
            return self._result(json.dumps({"db_host": "db", "db_name": "questionbank_parity",
                "storage": "/workspace/backend/storage", "algorithm": "HS256", "bypass": "0", "redis_host": "redis"}))
        if argv[1] == "ps":
            kind = "container"
        elif argv[2] == "ls":
            kind = argv[1]
        else:
            kind = argv[1] if argv[1] in ("network", "volume") else "container"
            ident = argv[-1]
            item = self.resources[kind][ident].copy()
            if self.bad_label and kind == "network":
                item["Labels"] = dict(item["Labels"], **{"io.mathagent.parity.environment": "foreign"})
            return self._result(json.dumps([item]))
        return self._result("".join(ident + "\n" for ident in self.resources[kind]))

    def _item(self, kind, ident):
        labels = {"com.docker.compose.project": self.state["project"],
                  "io.mathagent.parity.environment": self.state["environment_id"]}
        if kind == "container":
            labels["com.docker.compose.service"] = ident
            return {"Id": ident, "Image": "sha256:" + "e" * 64, "Config": {"Labels": labels},
                    "State": {"Health": {"Status": "healthy"}},
                    "NetworkSettings": {"Ports": {"8000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "18000"}]}}}
        return {"Name" if kind == "volume" else "Id": ident, "Labels": labels}

    @staticmethod
    def _safe(argv, kwargs):
        assert kwargs.get("shell") is False
        assert "PARITY_JWT_SECRET" not in kwargs["env"]
        assert "SECRET_FROM_HOST" not in kwargs["env"]
        assert "--project-name" in argv or argv[:2] in (["docker", "ps"], ["docker", "network"],
                                                         ["docker", "volume"], ["docker", "inspect"],
                                                         ["docker", "image"], ["docker", "exec"])

    @staticmethod
    def _result(stdout, code=0):
        import subprocess
        return subprocess.CompletedProcess([], code, stdout, "")


if __name__ == "__main__":
    unittest.main()
