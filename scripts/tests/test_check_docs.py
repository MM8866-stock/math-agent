"""scripts/check_docs.py 的标准库单元测试（不依赖外部包）。"""

from __future__ import annotations

import contextlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from scripts import check_docs


def _write(base: Path, rel: str, content: str) -> Path:
    path = base / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _build_minimal_valid_repo(root: Path) -> None:
    """构建一个满足全部文档规范的最小仓库骨架。"""
    _write(root, "backend/app/api/imports.py", "# stub\n")
    _write(root, "README.md", "# 项目\n\n见 [文档索引](docs/README.md) 与 `backend/app/api/imports.py`。\n")
    _write(
        root,
        "docs/README.md",
        "\n".join(
            [
                "# 项目文档索引",
                "",
                "| 目录 | 索引 |",
                "|---|---|",
                "| guides | [README](guides/README.md) |",
                "| engineering | [README](engineering/README.md) |",
                "| standards | [README](engineering/standards/README.md) |",
                "| architecture | [README](engineering/architecture/README.md) |",
                "| decisions | [ADR](engineering/decisions/架构决策记录.md) |",
                "| delivery | [README](delivery/README.md) |",
                "| specs | [README](delivery/specs/README.md) |",
                "| plans | [README](delivery/plans/README.md) |",
                "| reports | [README](delivery/reports/README.md) |",
                "| archive | [README](delivery/archive/README.md) |",
                "",
            ]
        ),
    )
    _write(root, "docs/delivery/archive/README.md", "# 归档\n")
    _write(root, "docs/guides/README.md", "# 指南\n\n- [部署指南](<部署指南.md>)：说明。\n")
    _write(root, "docs/guides/部署指南.md", "# 部署指南\n\n查看 `backend/app/api/imports.py`。\n")
    _write(root, "docs/engineering/README.md", "# 工程文档\n")
    _write(
        root,
        "docs/engineering/standards/README.md",
        "# 规范索引\n\n- [文档规范](docs-guidelines.md)\n- [后端](backend/index.md)\n- [前端](frontend/index.md)\n",
    )
    _write(root, "docs/engineering/standards/docs-guidelines.md", "# 文档规范\n")
    _write(root, "docs/engineering/standards/backend/index.md", "# 后端规范\n")
    _write(root, "docs/engineering/standards/frontend/index.md", "# 前端规范\n")
    _write(root, "docs/engineering/architecture/README.md", "# 架构\n\n- [系统架构](系统架构.md)\n")
    _write(root, "docs/engineering/architecture/系统架构.md", "# 系统架构\n")
    _write(
        root,
        "docs/engineering/decisions/架构决策记录.md",
        "# 架构决策记录\n\n- [ADR-0001](0001-首条决策.md)\n",
    )
    _write(root, "docs/engineering/decisions/0001-首条决策.md", "# ADR-0001: 首条决策\n")
    _write(root, "docs/delivery/README.md", "# 交付文档\n")
    _write(
        root,
        "docs/delivery/specs/README.md",
        "# 设计文档\n\n- [示例设计](2026-12-01-示例设计.md)：说明。\n",
    )
    _write(
        root,
        "docs/delivery/specs/2026-12-01-示例设计.md",
        "---\nid: sample-spec\n---\n\n# 示例设计\n\n- 状态：已批准\n",
    )
    _write(
        root,
        "docs/delivery/plans/README.md",
        "# 实施计划\n\n- [示例计划](2026-12-01-示例计划.md)：见[示例设计](../specs/2026-12-01-示例设计.md)。\n",
    )
    _write(
        root,
        "docs/delivery/plans/2026-12-01-示例计划.md",
        "# 示例计划\n\n- 状态：已实施\n",
    )
    _write(
        root,
        "docs/delivery/reports/README.md",
        "\n".join(
            [
                "# 报告索引",
                "",
                "- [示例报告](2026-12-01-示例报告.md)：说明。",
                "- [集成测试记录](集成测试记录.md)",
                "- [集成测试条目 A](集成测试记录.md#entry-a)",
                "- [调研分析](analysis/2026-12-02-调研分析.md)：说明。",
                "- 历史合并记录（已并入 [示例报告](2026-12-01-示例报告.md) §2）：附注不视为重复登记。",
                "",
            ]
        ),
    )
    _write(root, "docs/delivery/reports/2026-12-01-示例报告.md", "# 示例报告\n")
    _write(root, "docs/delivery/reports/集成测试记录.md", "# 集成测试记录\n")
    _write(root, "docs/delivery/reports/analysis/2026-12-02-调研分析.md", "# 调研分析\n")


class CheckDocsTest(unittest.TestCase):
    def test_minimal_valid_repo_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            findings, stats = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(findings, [])
            self.assertGreater(stats["files_checked"], 10)
            self.assertGreater(stats["relative_links_checked"], 10)

    def test_detects_broken_relative_link_and_ignores_code_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(
                root,
                "docs/guides/部署指南.md",
                "\n".join(
                    [
                        "# 部署指南",
                        "",
                        "```markdown",
                        "[代码块中的假链接](not-exist-in-code.md)",
                        "```",
                        "",
                        "行内代码 `[忽略](also-ignored.md)`。",
                        "真实断链：[缺失文件](<不存在的指南.md#sec>)。",
                        "",
                    ]
                ),
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            link_findings = [f for f in findings if f.rule == "relative_link"]
            self.assertEqual(len(link_findings), 1)
            self.assertEqual(link_findings[0].file, "docs/guides/部署指南.md")
            self.assertEqual(link_findings[0].line, 8)

    def test_detects_missing_and_duplicate_index_entries(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(root, "docs/delivery/plans/2026-12-03-未登记计划.md", "# 未登记计划\n\n- 状态：草案\n")
            _write(
                root,
                "docs/delivery/plans/README.md",
                "\n".join(
                    [
                        "# 实施计划",
                        "",
                        "- [示例计划](<2026-12-01-示例计划.md>)：状态 A。",
                        "- [示例计划](<2026-12-01-示例计划.md>)：状态 B（重复登记）。",
                        "",
                    ]
                ),
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            rules = {(f.rule, f.file) for f in findings}
            self.assertIn(("index_missing", "docs/delivery/plans/README.md"), rules)
            self.assertIn(("index_duplicate", "docs/delivery/plans/README.md"), rules)

    def test_detects_naming_violations(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(root, "docs/delivery/specs/无日期设计.md", "# 无日期设计\n\n- 状态：草案\n")
            _write(root, "docs/guides/2026-12-01-带日期指南.md", "# 带日期指南\n")
            _write(root, "docs/delivery/reports/2026-12-01-draft报告.md", "# 草稿报告\n")
            _write(root, "docs/engineering/decisions/无编号决策.md", "# 无编号决策\n")

            findings, _ = check_docs.check_repository(root, use_baseline=False)
            naming_files = {f.file for f in findings if f.rule == "naming"}
            self.assertEqual(
                naming_files,
                {
                    "docs/delivery/specs/无日期设计.md",
                    "docs/guides/2026-12-01-带日期指南.md",
                    "docs/delivery/reports/2026-12-01-draft报告.md",
                    "docs/engineering/decisions/无编号决策.md",
                },
            )

    def test_detects_encoding_heading_and_missing_status(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(root, "docs/guides/部署指南.md", "# 标题一\n\n含乱码 \ufffd\n\n# 标题二\n")
            _write(root, "docs/delivery/specs/2026-12-01-示例设计.md", "# 示例设计\n\n正文缺少状态行。\n")

            findings, _ = check_docs.check_repository(root, use_baseline=False)
            by_rule = {f.rule for f in findings}
            self.assertIn("encoding", by_rule)
            self.assertIn("heading", by_rule)
            self.assertIn("missing_status", by_rule)

    def test_detects_stale_repo_path_in_long_term_docs_but_skips_reports(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(
                root,
                "docs/guides/部署指南.md",
                "# 部署指南\n\n现存路径 `backend/app/api/imports.py`，失效路径 `backend/app/api/deleted.py`，占位 `backend/app/<域>.py`。\n",
            )
            # 历史报告中的旧路径按策略不报错
            _write(
                root,
                "docs/delivery/reports/2026-12-01-示例报告.md",
                "# 示例报告\n\n当时改了 `backend/app/api/historical_deleted.py`。\n",
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            stale = [f for f in findings if f.rule == "stale_repo_path"]
            self.assertEqual(len(stale), 1)
            self.assertEqual(stale[0].file, "docs/guides/部署指南.md")
            self.assertIn("backend/app/api/deleted.py", stale[0].message)

    def test_cli_json_output_and_exit_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = check_docs.main(["--repo-root", str(root), "--no-baseline", "--json"])
            self.assertEqual(rc, 0)
            payload = json.loads(buf.getvalue())
            self.assertEqual(payload["status"], "PASS")
            self.assertEqual(payload["findings"], [])

    def test_archive_dir_exempt_from_active_rules_but_checks_links(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(
                root,
                "docs/delivery/archive/plans/legacy-no-date.md",
                "# 历史无状态计划\n\n无状态行但合法链接：[归档说明](../README.md)。\n",
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(findings, [])

            _write(
                root,
                "docs/delivery/archive/plans/legacy-broken.md",
                "# 历史断链\n\n[缺失目标](../not-found.md)。\n",
            )
            findings2, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual([f.rule for f in findings2], ["relative_link"])

    def test_detects_md_line_anchor_but_allows_code_and_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(
                root,
                "docs/guides/部署指南.md",
                "\n".join(
                    [
                        "# 部署指南",
                        "",
                        "代码行号可用：[入口](<../../backend/app/api/imports.py#L10-L20>)。",
                        "章节锚点可用：[设计](<../delivery/specs/2026-12-01-示例设计.md#示例设计>)。",
                        "行号锚点禁止：[设计](<../delivery/specs/2026-12-01-示例设计.md#L5>)。",
                        "区间同样禁止：[计划](../delivery/plans/2026-12-01-示例计划.md#L3-L9)。",
                        "",
                    ]
                ),
            )
            _write(
                root,
                "docs/delivery/archive/reports/2026-01-01-历史.md",
                "# 历史\n\n[旧行号](<../README.md#L3>)。\n",
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            anchors = [f for f in findings if f.rule == "md_line_anchor"]
            self.assertEqual([(f.file, f.line) for f in anchors], [
                ("docs/guides/部署指南.md", 5),
                ("docs/guides/部署指南.md", 6),
            ])
            self.assertEqual([f for f in findings if f.rule != "md_line_anchor"], [])

    def test_detects_overlong_index_entry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            long_summary = "很长的摘要" * 60
            _write(
                root,
                "docs/delivery/specs/README.md",
                "\n".join(
                    [
                        "# 设计文档",
                        "",
                        "| 日期 | 设计 | 状态 |",
                        "|---|---|---|",
                        f"| 2026-12-01 | [示例设计](<2026-12-01-示例设计.md>) | {long_summary} |",
                        "",
                        "非条目段落不受限：" + long_summary,
                        "",
                    ]
                ),
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(
                [(f.rule, f.file, f.line) for f in findings],
                [("index_entry_length", "docs/delivery/specs/README.md", 5)],
            )

    def test_detects_active_deprecated_without_false_positive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _build_minimal_valid_repo(root)
            _write(
                root,
                "docs/delivery/plans/2026-12-01-示例计划.md",
                "# 示例计划\n\n- 状态：现行路线图（替代已归档的旧路线图）\n",
            )
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(findings, [])

            for status in ("- 状态：已替代（被新设计替代）", "> **状态**：**已弃用**", "- 状态：已淘汰"):
                _write(
                    root,
                    "docs/delivery/specs/2026-12-01-示例设计.md",
                    f"# 示例设计\n\n{status}\n",
                )
                findings, _ = check_docs.check_repository(root, use_baseline=False)
                self.assertEqual(
                    [(f.rule, f.file) for f in findings],
                    [("active_deprecated", "docs/delivery/specs/2026-12-01-示例设计.md")],
                    status,
                )

    @unittest.skipUnless(shutil.which("git"), "需要 git")
    def test_git_view_ignores_runtime_artifacts_but_flags_untracked_leftovers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            _build_minimal_valid_repo(root)
            _write(root, ".gitignore", ".env\n__pycache__/\nnode_modules/\n")
            # 只剩被忽略缓存的历史残留目录：本机存在，干净检出中不存在
            _write(root, "backend/app/leftover/__pycache__/x.pyc", "")
            _write(
                root,
                "docs/guides/部署指南.md",
                "\n".join(
                    [
                        "# 部署指南",
                        "",
                        "复制 `backend/.env` 并查看 `backend/app/api/imports.py`，依赖装在 `frontend/node_modules`。",
                        "残留目录 `backend/app/leftover/`。",
                        "依赖文档 [Next](<../../frontend/node_modules/next/dist/docs/x.md>)。",
                        "",
                    ]
                ),
            )
            subprocess.run(["git", "init", "-q", str(root)], check=True)
            findings, _ = check_docs.check_repository(root, use_baseline=False)
            self.assertEqual(
                [(f.rule, f.line) for f in findings],
                [("stale_repo_path", 4)],
            )
            self.assertIn("backend/app/leftover", findings[0].message)

    def test_actual_repository_passes_with_baseline(self) -> None:
        findings, stats = check_docs.check_repository(check_docs.REPO_ROOT, use_baseline=True)
        self.assertEqual(
            findings,
            [],
            f"实际仓库文档校验失败：{findings}",
        )
        self.assertGreater(stats["files_checked"], 100)
        # 基线不得有死条目：已清理的历史项必须同步从 STALE_PATH_BASELINE 删除。
        self.assertEqual(stats["stale_baseline_hits"], len(check_docs.STALE_PATH_BASELINE))


if __name__ == "__main__":
    unittest.main()
