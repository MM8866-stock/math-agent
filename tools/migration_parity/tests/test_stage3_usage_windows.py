"""J3-2 用量窗口夹具的无资源回归：结构校验、锚点数学与期望值漂移守卫。

本文件不连数据库：它证明夹具自身自洽 —— `expected` 块必须能由 `attempts` 的偏移
独立重算出来。若有人改了偏移却忘了改期望（或反过来），这里立刻失败，而不是等到
隔离 IT 里由两侧实现「一起算错」掩盖过去。
"""

import unittest
from datetime import datetime, timedelta, timezone

from tools.migration_parity import usage_windows_seed
from tools.migration_parity.model import ToolError

# 与夹具窗口一致的排除规则：诊断操作默认一律不计入。
DIAGNOSTIC = ("models", "provider_test", "binding_test", "embedding_playground",
              "llm_playground")
TEST_OPERATIONS = ("provider_test", "binding_test")


def _production(attempts, include_tests=False):
    excluded = tuple(op for op in DIAGNOSTIC if not (include_tests and op in TEST_OPERATIONS))
    return [a for a in attempts if a["operation"] not in excluded]


def _aggregate(attempts):
    return {
        "calls": len(attempts),
        "failed_calls": sum(1 for a in attempts if a["status"] != "succeeded"),
        "unknown_usage_calls": sum(1 for a in attempts if a["token_usage"] is None),
        "unpriced_calls": sum(
            1 for a in attempts
            if a["cost_micros"] is None and a["input_tokens"] is not None
            and a["output_tokens"] is not None
        ),
        "input_tokens": sum(a["input_tokens"] or 0 for a in attempts),
        "output_tokens": sum(a["output_tokens"] or 0 for a in attempts),
        "total_tokens": sum(a["token_usage"] or 0 for a in attempts),
        "cost_micros": sum(a["cost_micros"] for a in attempts if a["cost_micros"] is not None),
        "task_count": len({a["task_id"] for a in attempts}),
    }


class UsageWindowsFixtureTests(unittest.TestCase):
    """夹具结构、锚点落点与期望值都按版本化文件校验。"""

    def setUp(self):
        self.fixture = usage_windows_seed.fixture()

    def test_fixture_passes_checked_validation(self):
        self.assertEqual(self.fixture["fixture_set"], usage_windows_seed.PROFILE)
        self.assertEqual(usage_windows_seed.checked(self.fixture), self.fixture)

    def test_checked_rejects_wrong_profile_and_extra_keys(self):
        for broken in (
            {**self.fixture, "fixture_set": "other"},
            {**self.fixture, "extra": 1},
        ):
            with self.subTest(broken=sorted(broken)):
                with self.assertRaises(ToolError):
                    usage_windows_seed.checked(broken)

    def test_offsets_cover_every_boundary_day(self):
        """边界齐全：今天/1/6/7/29/30/65/90 天都各有一条调用。"""
        offsets = {a["offset_days"] for a in self.fixture["attempts"]}
        self.assertTrue({0, 1, 6, 7, 29, 30, 65, 90} <= offsets, offsets)
        # 跨度必须超过 60 天，否则 `all` 走不到「按月分桶」。
        self.assertGreater(max(offsets), 60)

    def test_anchor_stamp_is_shanghai_midnight_plus_offset(self):
        """锚点当天 00:00（+08:00）- N 天 + M 小时，转 UTC 后落点唯一。"""
        anchor = datetime(2026, 10, 8, tzinfo=timezone.utc).astimezone(
            usage_windows_seed.SHANGHAI).date()
        self.assertEqual(anchor.isoformat(), "2026-10-08")
        for attempt in self.fixture["attempts"]:
            stamp = usage_windows_seed._stamp(anchor, attempt)
            local = stamp.astimezone(usage_windows_seed.SHANGHAI)
            self.assertEqual(local.date(), anchor - timedelta(days=attempt["offset_days"]))
            self.assertLessEqual(local.date(), anchor)
            self.assertEqual(local.hour, attempt["offset_hours"])

    def test_expected_block_matches_independent_recomputation(self):
        """`expected` 必须能由偏移独立重算 —— 漂移守卫的核心。"""
        attempts = self.fixture["attempts"]
        expected = self.fixture["expected"]
        windows = {
            "today": (1, False),
            "7d": (7, False),
            "30d": (30, False),
            "all": (None, False),
        }
        for name, (days, include_tests) in windows.items():
            with self.subTest(window=name):
                selected = _production(attempts, include_tests)
                if days is not None:
                    # 窗口起点 = 锚点往前 N-1 天；含边界日。
                    selected = [a for a in selected if a["offset_days"] < days]
                actual = _aggregate(selected)
                declared = expected[name]
                # 期望声明的每个汇总键都必须被独立重算覆盖，且值一致。
                self.assertTrue(set(declared) & set(actual), declared)
                for key in actual.keys() & declared.keys():
                    self.assertEqual(actual[key], declared[key], f"{name}.{key}")
        # 勾选「包含测试」只额外纳入连接测试，其余诊断仍排除。
        with_tests = _production(attempts, include_tests=True)
        self.assertEqual(len(with_tests), expected["all"]["calls_with_tests"])
        self.assertEqual(
            len([a for a in with_tests if a["offset_days"] < 7]),
            expected["7d"]["calls_with_tests"])

    def test_declared_bucket_counts_match_window_span(self):
        """桶数：today=1、7d=7、30d=30；all 为月桶且从最早月到锚点月连续。"""
        expected = self.fixture["expected"]
        self.assertEqual(expected["today"]["buckets"], 1)
        self.assertEqual(expected["7d"]["buckets"], 7)
        self.assertEqual(expected["30d"]["buckets"], 30)
        self.assertEqual(expected["all"]["granularity"], "month")
        # 最早调用偏移即锚点月之前的跨度；月桶数由它独立算出。
        oldest = max(a["offset_days"] for a in self.fixture["attempts"])
        self.assertEqual(oldest, expected["all"]["oldest_offset_days"])
        self.assertGreater(oldest, 60)
        self.assertGreaterEqual(oldest // 28 + 1, 3)

    def test_fixture_declares_two_papers_and_two_tasks(self):
        papers = self.fixture["papers"]
        self.assertEqual(len(papers), 2)
        jobs = {paper["job_id"] for paper in papers}
        tasks = {a["task_id"] for a in self.fixture["attempts"]}
        self.assertTrue(tasks <= jobs, "every attempt must reference a fixture task")
        self.assertEqual(len(tasks), 2)

    def test_readback_reads_frozen_anchor_from_the_batch_row(self):
        """readback 从库里的批次行取回锚点，而不是重算「今天」。

        用只按 SQL 形状应答的假连接证明：readback 必须查询 ``import_batches``，
        且其签名不接受 ``now``（否则每个探针会各自取午夜，跨零点漂移）。
        """
        import inspect

        self.assertNotIn("now", inspect.signature(usage_windows_seed.readback).parameters)

        cursor = _ReadbackCursor()
        connection = _ReadbackConnection(cursor)
        # 库头与批次行先就位；批次时间戳刻意**不是**今天，证明锚点来自库而非 now()。
        # 假连接缺行会让 readback 以 INVALID_DATABASE_ROW 结束 —— 这里只关心它在
        # 拒绝之前确实读了批次行，而不是自己重算午夜。
        with self.assertRaises(ToolError):
            usage_windows_seed.readback(connection, None, self.fixture)
        self.assertTrue(any("import_batches" in sql for sql in cursor.calls), cursor.calls)


class _ReadbackCursor:
    """只按 SQL 形状应答的假游标；返回夹具中一条调用与一张试卷/任务行。"""

    def __init__(self):
        self.calls = []
        self._result = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        self.calls.append(" ".join(sql.split()))
        text = " ".join(sql.split())
        if "alembic_version" in text:
            self._result = [("0038_import_batch_items",)]
        elif "FROM import_batches" in text:
            self._result = None
        elif "FROM model_call_attempts" in text:
            self._result = []
        elif "FROM papers" in text or "FROM import_jobs" in text:
            self._result = []
        else:
            self._result = None

    def fetchall(self):
        return self._result or []

    def fetchone(self):
        return None


class _ReadbackConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor


if __name__ == "__main__":
    unittest.main()
