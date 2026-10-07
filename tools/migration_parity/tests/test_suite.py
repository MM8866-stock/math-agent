"""套件的 pair 覆盖、失败优先级、核心报告边界与无资源调度。"""

import contextlib
import io
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.migration_parity.format import canonical_bytes
from tools.migration_parity.model import ToolError
from tools.migration_parity.suite import (_child_env, _core_report, _jwt_secret, _targets,
                                          expected_pairs, main, report_pairs, run_scope, summarize)


class SuiteTests(unittest.TestCase):
    """固定范围套件的汇总与退出码回归。"""
    def setUp(self):
        """准备 unit scope 与报告工厂。"""
        self.scope = {"scope_id": "unit", "targets": ["python", "java"],
                      "case_ids": ["one", "two"], "required_capabilities": ["unit"],
                      "claims_full_dual": False}

    def report(self, target, case_id, status="PASS", capabilities=None):
        """构造一条最小报告。"""
        return {"case_id": case_id, "target": target, "status": status,
                "capability_ids": ["unit"] if capabilities is None else capabilities}

    def test_prepare_before_every_case_and_target(self):
        """每个目标与用例之前都要先 prepare。"""
        events = []

        def prepare(target, case_id):
            events.append(("prepare", target, case_id))
            return Path("/synthetic/ticket.json")

        def run(target, case_id, ticket):
            events.append(("run", target, case_id))
            return self.report(target, case_id)

        summary, code = run_scope(self.scope, prepare=prepare, run=run)
        self.assertEqual(code, 0)
        expected = []
        for target in ["python", "java"]:
            for case_id in ["one", "two"]:
                expected.extend([("prepare", target, case_id), ("run", target, case_id)])
        self.assertEqual(events, expected)
        self.assertFalse(summary["claims_full_dual"])
        self.assertEqual(expected_pairs(self.scope), {(t, c) for t in ("python", "java") for c in ("one", "two")})

    def test_missing_java_and_skip_are_not_success(self):
        """缺 java 目标或出现 SKIP 都不算成功。"""
        scope = dict(self.scope, case_ids=["one"])
        report = self.report("python", "one")
        self.assertEqual(summarize(scope, [report])[1], 2)
        skipped = dict(report, target="java", status="SKIP")
        self.assertEqual(summarize(scope, [report, skipped])[1], 2)

    def test_duplicate_extra_missing_and_target_capability(self):
        """重复、多余、缺失与目标能力不符都要报错。"""
        reports = [self.report(t, c) for t in ("python", "java") for c in ("one", "two")]
        self.assertEqual(report_pairs(reports), (expected_pairs(self.scope), False))
        self.assertEqual(summarize(self.scope, reports + [reports[0]])[1], 2)
        self.assertEqual(summarize(self.scope, reports + [self.report("python", "three")])[1], 2)
        summary, code = summarize(self.scope, reports[:-1])
        self.assertEqual((code, summary["missing"]), (2, [{"target": "java", "case_id": "two"}]))
        summary, code = summarize(self.scope, [*reports[:-1], self.report("java", "two", capabilities=[])])
        self.assertEqual(code, 0)  # java 的另一用例仍覆盖 unit
        summary, code = summarize(self.scope, [self.report("python", "one"), self.report("python", "two"),
                                               self.report("java", "one", capabilities=[]),
                                               self.report("java", "two", capabilities=[])])
        self.assertEqual((code, summary["missing_capabilities"]["java"]), (2, ["unit"]))

    def test_exit_priority_and_prepare_failure_continues(self):
        """退出码优先级正确，且 prepare 失败后继续跑其余用例。"""
        reports = [self.report(t, c) for t in ("python", "java") for c in ("one", "two")]
        reports[0] = self.report("python", "one", "DIFF")
        self.assertEqual(summarize(self.scope, reports)[1], 1)
        reports[1] = self.report("python", "two", "ERROR")
        self.assertEqual(summarize(self.scope, reports)[1], 2)
        events = []

        def prepare(target, case_id):
            events.append((target, case_id))
            if case_id == "one":
                raise ToolError("PREPARE_FAILED")
            return Path("/synthetic/ticket")

        summary, code = run_scope(self.scope, prepare=prepare,
                                  run=lambda t, c, p: self.report(t, c))
        self.assertEqual((code, summary["counts"]["ERROR"]), (2, 2))
        self.assertEqual(len(events), 4)

    def test_invalid_scope_rejects_duplicate_case_id(self):
        """scope 中的重复用例 id 被拒绝。"""
        with self.assertRaises(ToolError):
            expected_pairs(dict(self.scope, case_ids=["one", "one"]))


class RealBoundaryTests(unittest.TestCase):
    """真实边界的无网络回归。"""
    def test_missing_build_fingerprints_or_roles_is_error(self):
        """缺少构建指纹或角色即报错。"""
        with tempfile.TemporaryDirectory() as directory:
            ticket = Path(directory) / "ticket.json"
            for report in ({"target": "python", "case_id": "one", "status": "PASS",
                            "capability_ids": ["unit"], "scope": "single-case", "mode": "record",
                            "claims_full_dual": False, "issues": [], "issue_count": 0},
                           {"target": "python", "case_id": "one", "status": "PASS",
                            "capability_ids": ["unit"], "scope": "single-case", "mode": "record",
                            "claims_full_dual": False, "issues": [], "issue_count": 0,
                            "environment": {"build": {}, "prepare_id": "x"}}):
                with self.subTest(report=report), self.assertRaises(ToolError):
                    _core_report(report, ticket, "python", "one", ["unit"], "synthetic-secret")
    def test_report_requires_each_build_roles_and_fingerprint(self):
        """报告必须逐项带构建角色与指纹。"""
        from tools.migration_parity.tests.support import environment_ticket

        with tempfile.TemporaryDirectory() as directory:
            ticket, fingerprints = environment_ticket(Path(directory))
            env = json.loads(ticket.read_text())
            base = {"mode": "record", "scope": "single-case", "target": "python", "case_id": "A-health-001",
                    "status": "PASS", "capability_ids": ["health"], "claims_full_dual": False,
                    "issues": [], "issue_count": 0, "fingerprints": fingerprints, "environment": env}
            self.assertEqual(_core_report(base, ticket, "python", "A-health-001", ["health"], "synthetic"), base)
            for missing in ("build", "roles", "fingerprints"):
                with self.subTest(missing=missing), self.assertRaises(ToolError):
                    report = dict(base)
                    if missing == "fingerprints":
                        report.pop(missing)
                    else:
                        report["environment"] = {key: value for key, value in env.items() if key != missing}
                    _core_report(report, ticket, "python", "A-health-001", ["health"], "synthetic")


    def test_runtime_env_whitelist(self):
        """runtime 环境变量只允许白名单项。"""
        with tempfile.TemporaryDirectory() as directory:
            runtime = Path(directory)
            (runtime / "runtime.env").write_text("PARITY_JWT_SECRET=" + "s" * 40 + "\nPARITY_DB_PASSWORD=do-not-export\n")
            (runtime / "runtime.env").chmod(0o600)
            self.assertEqual(_jwt_secret(runtime), "s" * 40)
            with patch.dict(os.environ, {"PARITY_DB_PASSWORD": "host-secret", "PYTHONPATH": "host-path",
                                              "PARITY_JWT_SECRET": "host-key"}):
                child = _child_env(secret=_jwt_secret(runtime))
                self.assertEqual(child["PARITY_JWT_SECRET"], "s" * 40)
                self.assertNotIn("PARITY_DB_PASSWORD", child)
                self.assertNotIn("PYTHONPATH", child)

    def test_help_and_argument_error_have_no_side_effect(self):
        """help 与参数错误不产生任何副作用。"""
        with patch("tools.migration_parity.suite.read_document", side_effect=AssertionError("file access")):
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as caught:
                main(["--help"])
            self.assertEqual(caught.exception.code, 0)
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                self.assertEqual(main(["record", "--unknown=synthetic-secret"]), 2)
            self.assertNotIn("synthetic-secret", errors.getvalue())

    def test_fixed_scope_preflight_rejects_unavailable_target_without_prepare(self):
        """目标不可用时预检即拒绝，且不执行 prepare。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runtime = root / "runtime"
            runtime.mkdir()
            scopes = root / "requests"
            scopes.mkdir()
            (scopes / "scopes.json").write_bytes(canonical_bytes({"unit": {
                "scope_id": "unit", "targets": ["python", "java"], "case_ids": ["A-health-001"],
                "required_capabilities": ["health"], "suite": "python-smoke.json"}}))
            source = Path(__file__).resolve().parents[1] / "requests/python-smoke.json"
            (scopes / "python-smoke.json").write_bytes(source.read_bytes())
            with patch("tools.migration_parity.suite.REQUESTS", scopes), \
                 patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
                 patch("tools.migration_parity.suite.environment._state", return_value={"image_id": "image"}), \
                 patch("tools.migration_parity.suite.subprocess.run", side_effect=AssertionError("prepare")):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = main(["record", "--runtime", str(runtime), "--scope", "unit",
                                 "--out", str(root / "output")])
            self.assertEqual(code, 2)
            self.assertIn("TARGET_NOT_AVAILABLE", err.getvalue())
            self.assertFalse((root / "output").exists())

    def test_prepare_failure_writes_report_and_summary_without_network(self):
        """prepare 失败也会写出报告与摘要，且不访问网络。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / "scratch"
            scratch.mkdir()
            runtime = scratch / "runtime"
            runtime.mkdir()
            scopes = root / "requests"
            scopes.mkdir()
            (scopes / "scopes.json").write_bytes(canonical_bytes({"unit": {
                "scope_id": "unit", "targets": ["python"], "case_ids": ["A-health-001"],
                "required_capabilities": ["health"], "suite": "python-smoke.json"}}))
            source = Path(__file__).resolve().parents[1] / "requests/python-smoke.json"
            (scopes / "python-smoke.json").write_bytes(source.read_bytes())
            out = scratch / "out"
            with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(scratch)}), \
                 patch("tools.migration_parity.suite.REQUESTS", scopes), \
                 patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
                 patch("tools.migration_parity.suite.environment._state", return_value={"image_id": "image"}), \
                 patch("tools.migration_parity.suite._jwt_secret", return_value="s" * 40), \
                 patch("tools.migration_parity.suite.subprocess.run", return_value=subprocess.CompletedProcess([], 2, b"", b"")):
                with contextlib.redirect_stdout(io.StringIO()):
                    code = main(["record", "--runtime", str(runtime), "--scope", "unit", "--out", str(out)])
            self.assertEqual(code, 2)
            self.assertEqual(json.loads((out / "summary.json").read_text())["counts"]["ERROR"], 1)
            self.assertEqual(json.loads((out / "reports/python/A-health-001.json").read_text())["issues"][0]["code"],
                             "PREPARE_FAILED")
            self.assertFalse((out / "candidates/A-health-001.json").exists())

    def test_mocked_prepare_then_core_diff_preserves_exit_one_and_environment(self):
        """打桩 prepare 后，核心差异仍保持退出码 1 与环境不变。"""
        from tools.migration_parity.tests.support import environment_ticket

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            scratch = root / "scratch"
            scratch.mkdir()
            runtime = scratch / "runtime"
            runtime.mkdir()
            scopes = root / "requests"
            scopes.mkdir()
            (scopes / "scopes.json").write_bytes(canonical_bytes({"unit": {
                "scope_id": "unit", "targets": ["python"], "case_ids": ["A-health-001"],
                "required_capabilities": ["health"], "suite": "python-smoke.json"}}))
            source = Path(__file__).resolve().parents[1] / "requests/python-smoke.json"
            (scopes / "python-smoke.json").write_bytes(source.read_bytes())
            ticket, fingerprints = environment_ticket(runtime, prepare_id="synthetic-unique")
            env = json.loads(ticket.read_text())
            calls = []

            def fake_subprocess(cmd, **kwargs):
                calls.append((cmd, kwargs["env"]))
                if "prepare-case" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, canonical_bytes({"ticket": str(ticket),
                        "prepare_id": "synthetic-unique"}), b"")
                self.assertEqual(cmd[3:5], ["tools.migration_parity.parity", "record"])
                report_path = Path(cmd[cmd.index("--report") + 1])
                report_path.write_bytes(canonical_bytes({"mode": "record", "scope": "single-case",
                    "target": "python", "case_id": "A-health-001", "status": "DIFF",
                    "capability_ids": ["health"], "claims_full_dual": False, "issues": [{"code": "MISMATCH"}],
                    "issue_count": 1, "fingerprints": fingerprints, "environment": env}))
                return subprocess.CompletedProcess(cmd, 1)

            out = scratch / "out"
            with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(scratch)}), \
                 patch("tools.migration_parity.suite.REQUESTS", scopes), \
                 patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
                 patch("tools.migration_parity.suite.environment._state", return_value={"image_id": "image"}), \
                 patch("tools.migration_parity.suite._jwt_secret", return_value="s" * 40), \
                 patch("tools.migration_parity.suite.subprocess.run", side_effect=fake_subprocess):
                with contextlib.redirect_stdout(io.StringIO()):
                    code = main(["record", "--runtime", str(runtime), "--scope", "unit", "--out", str(out)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads((out / "reports/python/A-health-001.json").read_text())["status"], "DIFF")
            self.assertEqual(json.loads((out / "summary.json").read_text())["counts"]["DIFF"], 1)
            self.assertEqual(len(calls), 2)
            self.assertNotIn("PARITY_JWT_SECRET", calls[0][1])
            self.assertEqual(calls[1][1]["PARITY_JWT_SECRET"], "s" * 40)
            self.assertFalse((out / "candidates/A-health-001.json").exists())


class DualTargetSuiteTests(unittest.TestCase):
    """S2-01.1：双端 compare 共用 Python approved；record/selfcheck 不准跨端。"""

    REQUESTS = Path(__file__).resolve().parents[1] / "requests"
    APPROVED = Path(__file__).resolve().parents[1] / "recordings/approved/stage1-read-v1"

    def java_state(self):
        """构造可用的 java runtime 状态。"""
        from tools.migration_parity import java_environment as java
        return {"target": "java", "project": "mathagent-parity-0123456789ab",
                "compose_sha256": java.source.sha(java.COMPOSE.read_bytes()),
                "revision": "a" * 40, "image_id": "sha256:" + "b" * 64}

    def scope(self, targets):
        """按给定目标构造 unit scope。"""
        return {"scope_id": "unit", "targets": targets, "case_ids": ["A-health-001"],
                "required_capabilities": ["health"]}


    def bundle(self, source):
        """取人工批准的 Python 候选并改写来源端，用于跨端拒绝的负例。"""
        value = json.loads((self.APPROVED / "A-health-001.json").read_text())
        value["source_target"] = source
        return canonical_bytes(value)
    def workspace(self):
        """搭建临时工作区与 scopes 目录。"""
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        scratch = root / "scratch"
        scratch.mkdir()
        runtime = scratch / "runtime"
        runtime.mkdir()
        scopes = root / "requests"
        scopes.mkdir()
        (scopes / "python-smoke.json").write_bytes((self.REQUESTS / "python-smoke.json").read_bytes())
        return root, scratch, runtime, scopes

    def write_scope(self, scopes, targets):
        """把 unit scope 写入 scopes.json。"""
        (scopes / "scopes.json").write_bytes(canonical_bytes({"unit": {
            **self.scope(targets), "suite": "python-smoke.json"}}))

    def test_dual_target_needs_compare_and_the_java_identity_preflight(self):
        """双端只在 compare 下成立，且 java 需要身份预检。"""
        self.assertEqual(_targets(self.scope(["python"]), "record", {}), ["python"])
        self.assertEqual(_targets(self.scope(["python", "java"]), "compare", self.java_state()),
                         ["python", "java"])
        for mode, state in (("record", self.java_state()), ("selfcheck", self.java_state()),
                            ("compare", {"image_id": "sha256:" + "b" * 64})):
            with self.subTest(mode=mode, state=state):
                with self.assertRaises(ToolError) as error:
                    _targets(self.scope(["python", "java"]), mode, state)
                self.assertEqual(error.exception.code, "TARGET_NOT_AVAILABLE")
        for mutate, code in ((lambda value: value.update(image_id=""), "JAVA_PARITY_IDENTITY_MISMATCH"),
                             (lambda value: value.update(compose_sha256="0" * 64), "CLEANUP_ONLY"),
                             (lambda value: value.update(target="python"), "TARGET_NOT_AVAILABLE")):
            with self.subTest(code=code):
                state = self.java_state()
                mutate(state)
                with self.assertRaises(ToolError) as error:
                    _targets(self.scope(["python", "java"]), "compare", state)
                self.assertEqual(error.exception.code, code)

    def test_compare_rejects_a_baseline_that_is_not_the_python_approved_one(self):
        """compare 拒绝非 python 已批准的基线。"""
        root, scratch, runtime, scopes = self.workspace()
        self.write_scope(scopes, ["python", "java"])
        baseline = root / "approved"
        baseline.mkdir()
        (baseline / "A-health-001.json").write_bytes(self.bundle(source="java"))
        with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(scratch)}), \
             patch("tools.migration_parity.suite.REQUESTS", scopes), \
             patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
             patch("tools.migration_parity.suite.environment._state", return_value=self.java_state()), \
             patch("tools.migration_parity.suite._jwt_secret", return_value="s" * 40), \
             patch("tools.migration_parity.suite.subprocess.run", side_effect=AssertionError("prepare")):
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                code = main(["compare", "--runtime", str(runtime), "--scope", "unit",
                             "--baseline", str(baseline), "--out", str(scratch / "out")])
        self.assertEqual(code, 2)
        self.assertIn("BASELINE_TARGET_MISMATCH", errors.getvalue())
        self.assertFalse((scratch / "out").exists())

    def test_record_never_accepts_a_dual_scope(self):
        """record 永不接受双端 scope。"""
        root, scratch, runtime, scopes = self.workspace()
        self.write_scope(scopes, ["python", "java"])
        with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(scratch)}), \
             patch("tools.migration_parity.suite.REQUESTS", scopes), \
             patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
             patch("tools.migration_parity.suite.environment._state", return_value=self.java_state()), \
             patch("tools.migration_parity.suite._jwt_secret", return_value="s" * 40), \
             patch("tools.migration_parity.suite.subprocess.run", side_effect=AssertionError("prepare")):
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                code = main(["record", "--runtime", str(runtime), "--scope", "unit",
                             "--out", str(scratch / "out")])
        self.assertEqual(code, 2)
        self.assertIn("TARGET_NOT_AVAILABLE", errors.getvalue())
        self.assertFalse((scratch / "out").exists())

    def test_dual_compare_reads_one_shared_approved_baseline_for_both_targets(self):
        """双端 compare 共用同一份已批准基线。"""
        root, scratch, runtime, scopes = self.workspace()
        self.write_scope(scopes, ["python", "java"])
        baseline = root / "approved"
        baseline.mkdir()
        (baseline / "A-health-001.json").write_bytes((self.APPROVED / "A-health-001.json").read_bytes())
        calls = []

        def fake_subprocess(cmd, **kwargs):
            calls.append(cmd)
            if "prepare-case" in cmd:
                return subprocess.CompletedProcess(cmd, 2, b"", b"")
            raise AssertionError("core must not run without a ticket")

        with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(scratch)}), \
             patch("tools.migration_parity.suite.REQUESTS", scopes), \
             patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
             patch("tools.migration_parity.suite.environment._state", return_value=self.java_state()), \
             patch("tools.migration_parity.suite._jwt_secret", return_value="s" * 40), \
             patch("tools.migration_parity.suite.subprocess.run", side_effect=fake_subprocess):
            with contextlib.redirect_stdout(io.StringIO()):
                code = main(["compare", "--runtime", str(runtime), "--scope", "unit",
                             "--baseline", str(baseline), "--out", str(scratch / "out")])
        self.assertEqual(code, 2)
        self.assertEqual([cmd[cmd.index("--target") + 1] for cmd in calls], ["python", "java"])
        self.assertEqual(len(calls), 2)
        summary = json.loads((scratch / "out/summary.json").read_text())
        self.assertEqual(summary["counts"]["ERROR"], 2)
        for target in ("python", "java"):
            report = json.loads((scratch / f"out/reports/{target}/A-health-001.json").read_text())
            self.assertEqual(report["issues"][0]["code"], "PREPARE_FAILED")

    def test_selfcheck_never_uses_the_other_side_candidate_before_prepare(self):
        """selfcheck 在 prepare 之前不使用对侧候选。"""
        root, scratch, runtime, scopes = self.workspace()
        self.write_scope(scopes, ["python"])
        baseline = root / "candidates"
        baseline.mkdir()
        (baseline / "A-health-001.json").write_bytes(self.bundle(source="java"))
        with patch.dict(os.environ, {"PI_SCRATCH_DIR": str(scratch)}), \
             patch("tools.migration_parity.suite.REQUESTS", scopes), \
             patch("tools.migration_parity.suite.environment._runtime", return_value=runtime), \
             patch("tools.migration_parity.suite.environment._state",
                   return_value={"image_id": "sha256:" + "b" * 64}), \
             patch("tools.migration_parity.suite._jwt_secret", return_value="s" * 40), \
             patch("tools.migration_parity.suite.subprocess.run", side_effect=AssertionError("prepare")):
            errors = io.StringIO()
            with contextlib.redirect_stderr(errors):
                code = main(["selfcheck", "--runtime", str(runtime), "--scope", "unit",
                             "--baseline", str(baseline), "--out", str(scratch / "out")])
        self.assertEqual(code, 2)
        self.assertIn("SELFCHECK_TARGET_MISMATCH", errors.getvalue())
        self.assertFalse((scratch / "out").exists())
