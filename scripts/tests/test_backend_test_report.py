"""用独立的收集清单和 JUnit 验证后端报告，避免触发应用测试夹具。"""

from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import backend_test_report as report


class BackendReportTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.enterContext(redirect_stdout(io.StringIO()))

    def run_dir(self, name, start=100):
        run = self.root / f"backend-l3-{name}"
        run.mkdir()
        report.write_json(
            run / "run.json",
            {
                "source": "local",
                "commit": "a" * 40,
                "dirty": True,
                "start": start,
            },
        )
        report.write_json(run / "collection.json", ["tests/test_case.py::test_one"])
        return run

    def junit(self, run, content="", name="test_one"):
        (run / "junit.xml").write_text(
            '<testsuite tests="500"><testcase classname="tests.test_case" '
            f'name="{name}">{content}</testcase></testsuite>'
        )

    def test_latest_attempt_and_last_complete_run_are_distinct(self):
        previous = self.run_dir("z")
        self.junit(previous, "<failure/>")
        with patch.object(report.time, "time", return_value=130):
            self.assertEqual(report.finish(previous, 1), 1)
        attempt = self.run_dir("a", 120)
        with patch.object(report.time, "time", return_value=140):
            self.assertEqual(report.finish(attempt, 2), 2)
        previous.touch()
        index = report.refresh(self.root)
        self.assertEqual(index["latest"]["status"], "incomplete")
        self.assertIsNone(index["latest"]["passed"])
        self.assertEqual(index["latest_complete"]["status"], "failed")
        self.assertEqual(index["latest_complete"]["failed_or_error"], 1)
        self.assertTrue(index["latest_complete"]["dirty"])
        self.assertEqual(len(index["history"]), 2)
        self.assertEqual(
            report.read_json(self.root / "backend-tests/latest.json"), index
        )

    def test_wrong_test_with_identical_count_fails_even_if_pytest_exited_zero(self):
        run = self.run_dir("partial")
        self.junit(run, name="test_other")
        self.assertEqual(report.finish(run, 0), 1)
        self.assertIsNone(report.refresh(self.root)["latest_complete"])
        self.assertTrue(report.read_json(run / "verify.json")["missing"])

    def test_malformed_summary_does_not_hide_verified_history(self):
        run = self.run_dir("good")
        self.junit(run)
        self.assertEqual(report.finish(run, 0), 0)
        broken = self.run_dir("broken")
        summary = report.read_json(run / "summary.json")
        del summary["elapsed_seconds"]
        report.write_json(broken / "summary.json", summary)
        (broken / "summary.md").touch()
        with redirect_stderr(io.StringIO()):
            index = report.refresh(self.root)
        self.assertEqual(index["pending"], [broken.name])
        self.assertEqual(index["latest_complete"]["directory"], run.name)
        self.assertIn(broken.name, (self.root / "backend-tests/latest.md").read_text())

    def test_ci_summary_counts_cases_and_keeps_raw_ids_out(self):
        run = self.run_dir("ci")
        meta = report.read_json(run / "run.json")
        report.write_json(run / "run.json", dict(meta, source="ci"))
        self.junit(run)
        (run / "junit.xml").rename(run / "unit.xml")
        for tier in ("offline_e2e", "migration", "db"):
            (run / f"{tier}.xml").write_text('<testsuite tests="0"/>')
        step = self.root / "job.md"
        with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(step)):
            self.assertEqual(report.finish(run, 0), 0)
        summary = report.read_json(run / "summary.json")
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["pass_rate_percent"], 100)
        self.assertEqual(step.read_text(), (run / "summary.md").read_text())
        self.assertNotIn("test_one", step.read_text())
        (run / "migration.xml").unlink()
        with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(step)):
            self.assertEqual(report.finish(run, 0), 1)
        self.assertIn("migration.xml", step.read_text())
        self.assertFalse(report.read_json(run / "summary.json")["complete"])

    def test_phoenix_same_day_reports_sort_by_wall_end_and_refresh_once(self):
        for sha, end in [("ffffffff", 250), ("aaaaaaaa", 495)]:
            run = self.root / f"phoenix-backend-{sha}-20261216"
            run.mkdir()
            (run / "wall-timing.txt").write_text(
                f"WALL_START=100\nWALL_END={end}\nWALL_ELAPSED={end - 100}\nRCS=0,0,0\n"
            )
            report.write_json(
                run / "verify.json",
                {
                    "ok": True,
                    "collected_count": 3,
                    "executed_count": 3,
                    "xml_total_seconds": 900,
                    "outcomes": {
                        "passed": 2,
                        "failed": 0,
                        "skipped": 1,
                        "setup_errors": 0,
                        "teardown_errors": 0,
                        "other_errors": 0,
                    },
                },
            )
        index = report.refresh(self.root)
        self.assertEqual(index["latest"]["commit"], "aaaaaaaa")
        self.assertEqual(index["latest"]["elapsed_seconds"], 395)
        self.assertEqual(index["latest"]["pass_rate_percent"], 100)
        self.assertEqual(report.refresh(self.root), index)
        self.assertIn("6:35", (self.root / "backend-tests/latest.md").read_text())

    def test_ci_sharded_l3_report_verifies_all_shards_and_fails_on_missing_shard(self):
        run = self.run_dir("ci-sharded")
        meta = report.read_json(run / "run.json")
        report.write_json(run / "run.json", dict(meta, source="ci"))
        report.write_json(
            run / "collection.json",
            [
                "tests/test_a.py::test_1",
                "tests/test_b.py::test_2",
                "tests/test_c.py::test_3",
            ],
        )
        report.write_json(run / "plan_summary.json", {"groups_count": 3})
        for idx, mod, case in [
            (0, "tests.test_a", "test_1"),
            (1, "tests.test_b", "test_2"),
            (2, "tests.test_c", "test_3"),
        ]:
            (run / f"shard-{idx}.xml").write_text(
                f'<testsuite tests="1"><testcase classname="{mod}" name="{case}" time="1.0"/></testsuite>'
            )

        step = self.root / "sharded_job.md"
        with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(step)):
            self.assertEqual(report.finish(run, 0), 0)
        summary = report.read_json(run / "summary.json")
        self.assertTrue(summary["complete"])
        self.assertEqual(summary["status"], "passed")
        self.assertEqual(summary["passed"], 3)

        # 若任意一片崩溃未产出 XML，必须 Fail-Closed 标记为 incomplete 并返回非零退出码。
        (run / "shard-2.xml").unlink()
        with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(step)):
            self.assertEqual(report.finish(run, 0), 1)
        broken_summary = report.read_json(run / "summary.json")
        self.assertFalse(broken_summary["complete"])
        self.assertEqual(broken_summary["missing_reports"], ["shard-2.xml"])
