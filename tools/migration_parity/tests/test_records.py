"""票据与基线测试：合成证据只验证工具，不代表真实环境。"""
import copy
import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from tools.migration_parity.evidence import claim_environment, finish_environment
from tools.migration_parity.model import ToolError
from tools.migration_parity.records import save_candidate, load_baseline, compare_bundle
from tools.migration_parity.tests.support import BASE_CASE
from tools.migration_parity.tests.support import environment_ticket
from tools.migration_parity.runtime import read_active, runtime_lock, write_control
from unittest.mock import patch


class EvidenceTests(unittest.TestCase):
    """票据与一次性领取的回归：合成证据只用于验证工具。"""
    def setUp(self):
        """打桩 verify_claim，避免测试触碰真实 runtime。"""
        verifier = patch("tools.migration_parity.environment.verify_claim")
        verifier.start()
        self.addCleanup(verifier.stop)

    def test_unattested_ticket_is_refused_before_consumption(self):
        """环境未确认时拒绝领取，且不产生 .used 标记。"""
        with tempfile.TemporaryDirectory() as directory:
            path, expected = environment_ticket(Path(directory))
            with patch("tools.migration_parity.environment.verify_claim", side_effect=ToolError("INVALID_RUNTIME_MARKER")):
                with self.assertRaisesRegex(ToolError, "INVALID_RUNTIME_MARKER"):
                    self.claim(path, expected)
            self.assertFalse(Path(str(path) + ".used").exists())

    def claim(self, path, fingerprints, **changes):
        """按给定指纹调用 claim_environment，可覆盖目标、用例与时刻。"""
        args = dict(target="python", case_id="A-health-001", expected=fingerprints, now=1001)
        args.update(changes)
        return claim_environment(path, **args)

    def test_bound_single_use_and_private_marker(self):
        """票据与目标/用例/指纹绑定，只能使用一次且标记为 0600。"""
        with tempfile.TemporaryDirectory() as directory:
            path, expected = environment_ticket(Path(directory))
            for changes in ({"target": "java"}, {"case_id": "other"},
                            {"expected": dict(expected, fixture_sha256="c" * 64)}):
                with self.subTest(changes=changes), self.assertRaises(ToolError):
                    self.claim(path, expected, **changes)
                self.assertFalse(Path(str(path) + ".used").exists())
            result = self.claim(path, expected)
            self.assertEqual(result["prepare_id"], "unit-run")
            self.assertEqual(Path(str(path) + ".used").stat().st_mode & 0o777, 0o600)
            with self.assertRaises(ToolError):
                self.claim(path, expected)

    def test_changed_preparation_or_evidence_never_consumes_ticket(self):
        """准备被顶替、证据被改或时间越界时都不消耗票据。"""
        for kind in ("prepare", "evidence", "expired", "future"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                path, expected = environment_ticket(root)
                now = 1001
                if kind == "prepare":
                    (root / "current-prepare.json").write_text('{"prepare_id":"new-run"}')
                elif kind == "evidence":
                    (root / "unit-run-readback.json").write_text("{}")
                else:
                    now = 1300 if kind == "expired" else 999
                with self.assertRaises(ToolError):
                    self.claim(path, expected, now=now)
                self.assertFalse(Path(str(path) + ".used").exists())

    def test_ticket_fields_roles_and_fingerprints_are_strict(self):
        """票据字段、角色与指纹必须严格闭合，越界路径也拒绝。"""
        for changes in ({"schema_version": True}, {"auth_bypass": True}, {"extra": 1},
                        {"expires_at": 100000}, {"case_sha256": "A" * 64},
                        {"roles": {"api": "java", "worker": None, "beat": None}},
                        {"build": {"kind": "java-api", "revision": "unit", "image_id": "unit"}},
                        {"evidence_file": "../outside.json"}, {"evidence_file": "/tmp/x"}):
            with self.subTest(changes=changes), tempfile.TemporaryDirectory() as directory:
                path, expected = environment_ticket(Path(directory))
                ticket = json.loads(path.read_text())
                ticket.update(changes)
                path.write_text(json.dumps(ticket))
                with self.assertRaises(ToolError):
                    self.claim(path, expected)
                self.assertFalse(Path(str(path) + ".used").exists())

    def test_symlinks_and_special_files_are_rejected(self):
        """票据、证据、目录的符号链接与 FIFO 都被拒绝。"""
        for kind in ("ticket", "evidence", "current", "parent", "fifo", "used"):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                runtime = root / "runtime"
                runtime.mkdir()
                path, expected = environment_ticket(runtime)
                victim = {"ticket": path, "evidence": runtime / "unit-run-readback.json",
                          "current": runtime / "current-prepare.json"}.get(kind)
                if victim:
                    victim.rename(root / "other.json")
                    victim.symlink_to(root / "other.json")
                elif kind == "parent":
                    runtime.rename(root / "moved")
                    runtime.symlink_to(root / "moved", target_is_directory=True)
                elif kind == "fifo":
                    path.unlink()
                    os.mkfifo(path)
                else:
                    Path(str(path) + ".used").symlink_to(root / "not-created")
                with self.assertRaises(ToolError):
                    self.claim(path, expected)
                self.assertFalse((root / "not-created").exists())

    def test_concurrent_claim_has_exactly_one_winner(self):
        """并发领取时只有一个成功者。"""
        with tempfile.TemporaryDirectory() as directory:
            path, expected = environment_ticket(Path(directory))
            def attempt(_):
                try:
                    self.claim(path, expected)
                    return "won"
                except ToolError:
                    return "lost"
            with ThreadPoolExecutor(max_workers=4) as pool:
                self.assertEqual(sorted(pool.map(attempt, range(4))), ["lost", "lost", "lost", "won"])


    def test_claim_active_finish_and_stale_prepare_are_serialized(self):
        """领取、active 与完成标记串行推进，重复领取被拒。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ticket, expected = environment_ticket(root)
            self.claim(ticket, expected)
            active = read_active(root)
            self.assertEqual(active["prepare_id"], "unit-run")
            self.assertEqual(active["ticket_file"], ticket.name)
            self.assertFalse((root / "unit-run.completed.json").exists())
            with self.assertRaises(ToolError):
                self.claim(ticket, expected)
            finish_environment(ticket)
            self.assertIsNone(read_active(root))
            self.assertEqual(json.loads((root / "unit-run.completed.json").read_text())["prepare_id"], "unit-run")
            self.assertTrue(Path(str(ticket) + ".used").exists())
            with self.assertRaises(ToolError):
                self.claim(ticket, expected)
            with self.assertRaises(ToolError):
                finish_environment(ticket)

    def test_foreign_active_refuses_claim_before_used_marker(self):
        """存在他人 active 时拒绝领取，且不留下 .used 标记。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ticket, expected = environment_ticket(root)
            write_control(root, ".active", {"schema_version": 1, "prepare_id": "other",
                          "ticket_file": "other.json", "pid": os.getpid(), "start_id": "different"}, exclusive=True)
            with self.assertRaisesRegex(ToolError, "CASE_ACTIVE"):
                self.claim(ticket, expected)
            self.assertFalse(Path(str(ticket) + ".used").exists())
            with self.assertRaises(ToolError):
                finish_environment(ticket)
            self.assertIsNotNone(read_active(root))

    def test_lock_conflict_rejects_claim_without_consuming(self):
        """runtime 锁被占用时拒绝领取，且不消耗票据。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ticket, expected = environment_ticket(root)
            with runtime_lock(root), self.assertRaisesRegex(ToolError, "RUNTIME_BUSY"):
                self.claim(ticket, expected)
            self.assertFalse(Path(str(ticket) + ".used").exists())
            self.assertIsNone(read_active(root))

def sample_bundle():
    """构造一份最小合法候选 bundle。"""
    return {"format_version": 1, "case_id": "A-health-001", "source_target": "python",
            "state": "candidate", "approval": None,
            "fingerprints": {"contract_revision": "smoke-v1", "fixture_set": "papers-v1",
                "dependency_profile": "none-v1", "schema_heads": ["unit-head"],
                "case_sha256": "a" * 64, "fixture_sha256": "b" * 64},
            "responses": [{"step_id": "request", "snapshot": {"status": 200,
                "headers": {"content-type": "application/json"},
                "body": {"kind": "json", "value": {"status": "ok"}}}}],
            "applied_rules": [{"step_id": "request", "compare": copy.deepcopy(BASE_CASE["compare"])}],
            "limitations": []}


class RecordTests(unittest.TestCase):
    """候选/基线 bundle 的读写与比较回归。"""
    def test_candidate_roundtrip_and_explicit_approval(self):
        """候选写出后不覆盖、可读回；批准必须显式写入。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "candidate"
            bundle = sample_bundle()
            path = save_candidate(root, bundle, set())
            self.assertEqual(path, root / "A-health-001.json")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(load_baseline(root, bundle["case_id"], approved_only=False), bundle)
            with self.assertRaises(ToolError):
                load_baseline(root, bundle["case_id"], approved_only=True)
            original = path.read_bytes()
            with self.assertRaises(ToolError):
                save_candidate(root, bundle, set())
            self.assertEqual(path.read_bytes(), original)
            bundle["state"] = "approved"
            bundle["approval"] = {"reference": "synthetic-review", "reviewed_at": "2026-09-28T00:00:00Z"}
            path.write_text(json.dumps(bundle))  # 测试显式批准，仅临时文件。
            self.assertEqual(load_baseline(root, bundle["case_id"], approved_only=True), bundle)

    def test_candidate_rejects_approved_paths_symlinks_and_secret(self):
        """拒绝 approved 路径、符号链接目录与含密钥的内容。"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "real").mkdir()
            (root / "link").symlink_to(root / "real", target_is_directory=True)
            for output in (root / "approved", root / "link" / "candidate"):
                with self.subTest(output=output.name), self.assertRaises(ToolError):
                    save_candidate(output, sample_bundle(), set())
            bundle = sample_bundle()
            bundle["responses"][0]["snapshot"]["body"]["value"]["password"] = "synthetic-leak"
            with self.assertRaises(ToolError) as caught:
                save_candidate(root / "sensitive", bundle, set())
            self.assertEqual(caught.exception.code, "SECRET_EXPOSURE")
            self.assertFalse((root / "sensitive").exists())

    def test_baseline_shape_identity_and_approval_are_checked(self):
        """基线的字段闭合、身份、批准与路径都必须合法。"""
        variants = [{"format_version": True}, {"state": "approved", "approval": None},
                    {"case_id": "other"}, {"responses": []}, {"unexpected": 1}]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "A-health-001.json"
            for changes in variants:
                bundle = sample_bundle()
                bundle.update(changes)
                path.write_text(json.dumps(bundle))
                with self.subTest(changes=changes), self.assertRaises(ToolError):
                    load_baseline(root, "A-health-001", approved_only=False)
            with self.assertRaises(ToolError):
                load_baseline(root, "../outside", approved_only=False)
            path.unlink()
            path.symlink_to(root / "absent")
            with self.assertRaises(ToolError):
                load_baseline(root, "A-health-001", approved_only=False)

    def test_compare_checks_fingerprints_rules_and_all_differences(self):
        """比较会核对指纹与规则，并返回全部差异而不截断。"""
        baseline, actual = sample_bundle(), sample_bundle()
        self.assertEqual(compare_bundle(baseline, actual, "python"), [])
        actual["source_target"] = "java"
        self.assertEqual(compare_bundle(baseline, actual, "java"), [])
        actual["responses"][0]["snapshot"]["body"]["value"] = {f"field{i}": i for i in range(120)}
        self.assertEqual(len(compare_bundle(baseline, actual, "java")), 121)
        for field in ("fixture_sha256", "schema_heads", "case_sha256"):
            actual = sample_bundle()
            actual["fingerprints"][field] = ["different"] if field == "schema_heads" else "c" * 64
            with self.subTest(field=field), self.assertRaises(ToolError):
                compare_bundle(baseline, actual, "python")
        actual = sample_bundle()
        actual["applied_rules"][0]["compare"]["ignore_paths"] = [
            {"path": "$.status", "reason": "synthetic", "approval": "synthetic"}]
        with self.assertRaises(ToolError):
            compare_bundle(baseline, actual, "python")

    def test_compare_rejects_missing_or_renamed_step_even_if_snapshot_matches(self):
        """即使快照相同，步骤缺失或改名也算合同不符。"""
        baseline = sample_bundle()
        actual = sample_bundle()
        actual["responses"][0]["step_id"] = "renamed"
        actual["applied_rules"][0]["step_id"] = "renamed"
        with self.assertRaisesRegex(ToolError, "BUNDLE_CONTRACT_MISMATCH"):
            compare_bundle(baseline, actual, "python")
        actual = sample_bundle()
        actual["responses"].append(copy.deepcopy(actual["responses"][0]))
        actual["responses"][1]["step_id"] = "additional"
        actual["applied_rules"].append({"step_id": "additional", "compare": copy.deepcopy(BASE_CASE["compare"])})
        with self.assertRaisesRegex(ToolError, "BUNDLE_CONTRACT_MISMATCH"):
            compare_bundle(baseline, actual, "python")
