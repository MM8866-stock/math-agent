"""scripts/new_doc.py 的标准库单元测试（不依赖外部包）。"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from scripts import check_docs, new_doc
from scripts.tests.test_check_docs import _build_minimal_valid_repo, _write


def _build_repo_with_table_indexes(root: Path) -> None:
    """在最小合规仓库上换成与真实仓库同构的表格索引与 ADR 小节。"""
    _build_minimal_valid_repo(root)
    _write(
        root,
        "docs/delivery/specs/README.md",
        "\n".join(
            [
                "# 设计文档",
                "",
                "| 日期 | 设计文档 | 状态与范围 |",
                "|---|---|---|",
                "| 2026-12-01 | [示例设计](<2026-12-01-示例设计.md>) | **已批准**：说明。 |",
                "",
            ]
        ),
    )
    _write(
        root,
        "docs/delivery/plans/README.md",
        "\n".join(
            [
                "# 实施计划",
                "",
                "| 日期 | 计划文档 | 状态与剩余重点 |",
                "|---|---|---|",
                "| 2026-12-01 | [示例计划](<2026-12-01-示例计划.md>) | **已实施**：说明。 |",
                "",
            ]
        ),
    )
    _write(
        root,
        "docs/delivery/reports/README.md",
        "\n".join(
            [
                "# 报告索引",
                "",
                "| 日期 | 报告 | 类型 | 一句话摘要与边界 |",
                "|---|---|---|---|",
                "| 2026-12-02 | [调研分析](<analysis/2026-12-02-调研分析.md>) | 调研 | 说明。 |",
                "| 2026-12-01 | [示例报告](<2026-12-01-示例报告.md>) | 验收 | 说明。 |",
                "",
                "- [集成测试记录](<集成测试记录.md>)：滚动日志。",
                "",
            ]
        ),
    )
    _write(
        root,
        "docs/engineering/decisions/架构决策记录.md",
        "\n".join(
            [
                "# 架构决策记录",
                "",
                "### 当前生效（业务与技术架构）",
                "",
                "- [ADR-0001: 首条决策](0001-首条决策.md) —— **已接受**（2026-12-01）",
                "",
            ]
        ),
    )


def _run(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = new_doc.main(argv)
    return rc, out.getvalue(), err.getvalue()


class NewDocTest(unittest.TestCase):
    def test_all_types_generate_docs_that_pass_check_docs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_repo_with_table_indexes(root)
            base = ["--repo-root", str(root), "--date", "2026-12-06"]
            cases = [
                ["spec", "新功能设计", "--summary", "新功能目标与边界。"],
                [
                    "plan",
                    "新功能实施计划",
                    "--summary",
                    "按设计分批实施。",
                    "--related",
                    "docs/delivery/specs/2026-12-06-新功能设计.md",
                ],
                ["report", "新功能验收", "--summary", "验收结果与边界。", "--title", "新功能 验收"],
                ["analysis", "新功能调研", "--summary", "调研结论。"],
                ["adr", "采用新方案"],
            ]
            for args in cases:
                rc, _, err = _run([*args, *base])
                self.assertEqual(rc, 0, f"{args}: {err}")

            expected = [
                "docs/delivery/specs/2026-12-06-新功能设计.md",
                "docs/delivery/plans/2026-12-06-新功能实施计划.md",
                "docs/delivery/reports/2026-12-06-新功能验收.md",
                "docs/delivery/reports/analysis/2026-12-06-新功能调研.md",
                "docs/engineering/decisions/0002-采用新方案.md",
            ]
            for rel in expected:
                self.assertTrue((root / rel).is_file(), rel)

            plan_text = (root / expected[1]).read_text(encoding="utf-8")
            self.assertIn("- 状态：草案", plan_text)
            self.assertIn("(<../specs/2026-12-06-新功能设计.md>)", plan_text)
            self.assertTrue(
                (root / expected[2]).read_text(encoding="utf-8").startswith("# 新功能 验收\n")
            )
            self.assertTrue(
                (root / expected[4]).read_text(encoding="utf-8").startswith("# ADR-0002: 采用新方案\n")
            )

            reports_index = (root / "docs/delivery/reports/README.md").read_text(encoding="utf-8")
            rows = [ln for ln in reports_index.splitlines() if ln.startswith("| 2026-")]
            # 新条目按日期倒序排在既有条目之前
            self.assertIn("2026-12-06", rows[0])
            self.assertIn("2026-12-06", rows[1])
            self.assertIn("| 调研 |", "".join(rows[:2]))
            self.assertIn("| 验收 |", "".join(rows[:2]))

            adr_index = (root / new_doc.ADR_INDEX_REL).read_text(encoding="utf-8")
            self.assertIn("- [ADR-0002: 采用新方案](0002-采用新方案.md) —— **提议**（2026-12-06）", adr_index)
            self.assertLess(adr_index.index("ADR-0002"), adr_index.index("ADR-0001"))

            findings, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(findings, [])

    def test_older_date_inserted_in_date_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_repo_with_table_indexes(root)
            rc, _, err = _run(
                ["report", "旧报告", "--summary", "补登。", "--date", "2026-11-30", "--repo-root", str(root)]
            )
            self.assertEqual(rc, 0, err)
            rows = [
                ln
                for ln in (root / "docs/delivery/reports/README.md").read_text(encoding="utf-8").splitlines()
                if ln.startswith("| 2026-")
            ]
            self.assertEqual([r.split("|")[1].strip() for r in rows], ["2026-12-02", "2026-12-01", "2026-11-30"])

    def test_rejects_invalid_input_and_existing_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_repo_with_table_indexes(root)
            base = ["--repo-root", str(root), "--summary", "说明。"]
            for topic in ("含 空格", "a:b", "x/y", "draft方案", "2026-12-06-带日期", "主题.md", ""):
                rc, _, err = _run(["spec", topic, *base])
                self.assertEqual(rc, 2, topic)
                self.assertIn("错误", err)

            rc, _, err = _run(["spec", "缺摘要", "--repo-root", str(root)])
            self.assertEqual(rc, 2)
            rc, _, err = _run(["spec", "坏日期", *base, "--date", "2026-13-01"])
            self.assertEqual(rc, 2)
            rc, _, err = _run(["plan", "坏关联", *base, "--related", "docs/不存在.md"])
            self.assertEqual(rc, 2)
            rc, _, err = _run(["spec", "超长摘要", "--repo-root", str(root), "--summary", "长" * 300])
            self.assertEqual(rc, 2)
            self.assertIn("超过上限", err)

            rc, _, err = _run(["spec", "示例设计", *base, "--date", "2026-12-01"])
            self.assertEqual(rc, 2)
            self.assertIn("已存在", err)

            # 所有失败都不得改动仓库
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(findings, [])
            self.assertFalse(any((root / "docs/delivery/specs").glob("*超长摘要*")))

    def test_dry_run_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_repo_with_table_indexes(root)
            index = root / "docs/delivery/specs/README.md"
            before = index.read_text(encoding="utf-8")
            rc, out, _ = _run(
                ["spec", "预览设计", "--summary", "预览。", "--dry-run", "--repo-root", str(root)]
            )
            self.assertEqual(rc, 0)
            self.assertIn("[dry-run]", out)
            self.assertEqual(index.read_text(encoding="utf-8"), before)
            self.assertFalse(any((root / "docs/delivery/specs").glob("*预览设计*")))


if __name__ == "__main__":
    unittest.main()
