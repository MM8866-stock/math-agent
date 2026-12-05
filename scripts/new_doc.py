"""按文档规范生成新文档骨架并登记索引（纯 Python 标准库）。

规则来源：docs/engineering/standards/docs-guidelines.md。生成结果保证通过
scripts/check_docs.py 的命名、标题、状态行、索引覆盖与索引长度检查；正文占位
需作者补全后再提交。

用法：
    python3 -S scripts/new_doc.py spec 主题 --summary "一句话说明"
    python3 -S scripts/new_doc.py plan 主题 --summary "…" --related docs/delivery/specs/2026-12-01-某设计.md
    python3 -S scripts/new_doc.py report 主题 --summary "…" [--kind 验收]
    python3 -S scripts/new_doc.py analysis 主题 --summary "…"
    python3 -S scripts/new_doc.py adr 主题
    追加 --dry-run 只预览、不写文件；--date YYYY-MM-DD 指定定稿日期。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import datetime as _dt
import os
from pathlib import Path
import re
import sys

try:  # 以模块方式导入（单元测试）
    from scripts import check_docs
except ModuleNotFoundError:  # 以脚本方式运行（sys.path[0] 为 scripts/）
    import check_docs  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parents[1]

DOC_TYPES: tuple[str, ...] = ("spec", "plan", "report", "analysis", "adr")

_FORBIDDEN_CHARS_RE = re.compile(r"[\s:/\\]")
_TABLE_SEPARATOR_RE = re.compile(r"^\|\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
_ROW_DATE_RE = re.compile(r"^\|\s*(\d{4}-\d{2}-\d{2})\s*\|")
_ADR_FILE_RE = re.compile(r"^(\d{4})-.+\.md$")
ADR_INDEX_REL = "docs/engineering/decisions/架构决策记录.md"
ADR_SECTION_HEADING = "### 当前生效（业务与技术架构）"


class NewDocError(Exception):
    """输入不合规或仓库结构不符合预期时抛出，CLI 以退出码 2 结束。"""


@dataclass(frozen=True)
class DocPlan:
    doc_rel: str
    doc_content: str
    index_rel: str
    index_content: str
    index_line: str


def _validate_topic(topic: str) -> str:
    topic = topic.strip()
    if not topic:
        raise NewDocError("主题不能为空")
    if topic.lower().endswith(".md"):
        raise NewDocError("主题不要带 .md 后缀")
    if _FORBIDDEN_CHARS_RE.search(topic):
        raise NewDocError(f"主题不能包含空白、冒号或斜杠：{topic!r}")
    if check_docs._DATE_PREFIX_RE.match(topic) or check_docs._ADR_PREFIX_RE.match(topic):
        raise NewDocError("主题不要自带日期或编号前缀，脚本会自动生成")
    lower = topic.lower()
    for token in check_docs.FORBIDDEN_FILENAME_TOKENS:
        if token in lower:
            raise NewDocError(f"主题包含会被 .gitignore 静默忽略的词 '{token}'")
    return topic


def _validate_date(raw: str | None) -> str:
    if raw is None:
        return _dt.date.today().isoformat()
    try:
        return _dt.date.fromisoformat(raw).isoformat()
    except ValueError as exc:
        raise NewDocError(f"日期须为 YYYY-MM-DD：{raw!r}") from exc


def _single_line(value: str, field: str) -> str:
    value = value.strip()
    if not value:
        raise NewDocError(f"{field} 不能为空")
    if "\n" in value or "|" in value:
        raise NewDocError(f"{field} 须为单行且不含 '|'")
    return value


def _relative_link(from_doc_rel: str, target_rel: str) -> str:
    return Path(os.path.relpath(target_rel, Path(from_doc_rel).parent.as_posix())).as_posix()


def _related_lines(repo_root: Path, doc_rel: str, related: list[str]) -> list[str]:
    links: list[str] = []
    for raw in related:
        rel = Path(raw).as_posix().removeprefix("./")
        target = repo_root / rel
        if not target.exists():
            raise NewDocError(f"关联文档不存在：{raw}")
        label = target.stem
        links.append(f"[{label}](<{_relative_link(doc_rel, rel)}>)")
    return links


def _header(date: str, status: str | None, related_links: list[str]) -> list[str]:
    lines = [f"- 日期：{date}"]
    if status:
        lines.append(f"- 状态：{status}")
    lines.append("- 关联：" + ("、".join(related_links) if related_links else "无（存在关联设计/计划时补充）"))
    return lines


_TEMPLATE_SECTIONS: dict[str, tuple[str, ...]] = {
    "spec": ("1. 目标", "2. 非目标", "3. 方案与取舍", "4. 接口、状态与数据流", "5. 验收条件"),
    "plan": ("1. 依赖与顺序", "2. 修改文件与接口约束", "3. 实施步骤", "4. 验证命令", "5. 验收条件", "6. 提交边界"),
    "report": ("1. 范围", "2. 实际操作", "3. 验证结果", "4. 证据", "5. 未完成项与边界"),
    "analysis": ("1. 问题与范围", "2. 方法与来源", "3. 发现", "4. 结论与边界"),
}

_DEFAULT_STATUS: dict[str, str | None] = {
    "spec": "草案",
    "plan": "草案",
    "report": None,
    "analysis": None,
    "adr": "提议",
}


def _render_doc(doc_type: str, title: str, header: list[str]) -> str:
    parts = [f"# {title}", "", *header, ""]
    for section in _TEMPLATE_SECTIONS[doc_type]:
        parts.extend([f"## {section}", "", "待补充。", ""])
    return "\n".join(parts)


def _render_adr(number: str, title: str, date: str, status: str) -> str:
    return "\n".join(
        [
            f"# ADR-{number}: {title}",
            "",
            f"**日期**: {date}",
            f"**状态**: {status}",
            "**决策者**: 待补充",
            "",
            "## 背景",
            "",
            "待补充。",
            "",
            "## 决策",
            "",
            "待补充。",
            "",
            "## 备选方案",
            "",
            "待补充。",
            "",
            "## 影响",
            "",
            "- **积极影响**: 待补充",
            "- **消极影响**: 待补充",
            "- **关联文档**: 待补充",
            "",
        ]
    )


def _insert_table_row(index_text: str, row: str, date: str, index_rel: str) -> str:
    """把新行按日期倒序插入索引中的第一张表；找不到表时报错而不是静默追加。"""
    lines = index_text.splitlines()
    sep_idx = next((i for i, ln in enumerate(lines) if _TABLE_SEPARATOR_RE.match(ln)), None)
    if sep_idx is None or sep_idx == 0:
        raise NewDocError(f"{index_rel} 中未找到索引表格，请手工登记")
    insert_at = sep_idx + 1
    idx = sep_idx + 1
    while idx < len(lines) and lines[idx].startswith("|"):
        m = _ROW_DATE_RE.match(lines[idx])
        if m and m.group(1) <= date:
            insert_at = idx
            break
        idx += 1
        insert_at = idx
    lines.insert(insert_at, row)
    trailing = "\n" if index_text.endswith("\n") else ""
    return "\n".join(lines) + trailing


def _table_columns(index_text: str) -> int:
    lines = index_text.splitlines()
    for i, ln in enumerate(lines):
        if _TABLE_SEPARATOR_RE.match(ln) and i > 0:
            return lines[i - 1].strip().strip("|").count("|") + 1
    return 0


def _next_adr_number(repo_root: Path) -> str:
    decisions = repo_root / "docs/engineering/decisions"
    if not decisions.is_dir():
        raise NewDocError("未找到 docs/engineering/decisions/ 目录")
    numbers = [int(m.group(1)) for p in decisions.iterdir() if (m := _ADR_FILE_RE.match(p.name))]
    return f"{(max(numbers) if numbers else 0) + 1:04d}"


def build_plan(
    repo_root: Path,
    doc_type: str,
    topic: str,
    *,
    date: str | None = None,
    title: str | None = None,
    status: str | None = None,
    summary: str | None = None,
    kind: str = "验收",
    related: list[str] | None = None,
) -> DocPlan:
    """计算待写入的文档与索引内容，不落盘。"""
    if doc_type not in DOC_TYPES:
        raise NewDocError(f"未知文档类型：{doc_type}")
    repo_root = repo_root.resolve()
    topic = _validate_topic(topic)
    date = _validate_date(date)
    title = _single_line(title, "标题") if title else topic
    status = _single_line(status, "状态") if status else _DEFAULT_STATUS[doc_type]

    if doc_type == "adr":
        number = _next_adr_number(repo_root)
        doc_name = f"{number}-{topic}.md"
        doc_rel = f"docs/engineering/decisions/{doc_name}"
        index_rel = ADR_INDEX_REL
        doc_content = _render_adr(number, title, date, status or "提议")
        index_line = f"- [ADR-{number}: {title}]({doc_name}) —— **{status}**（{date}）"
        index_path = repo_root / index_rel
        if not index_path.is_file():
            raise NewDocError(f"未找到 ADR 索引：{index_rel}")
        index_lines = index_path.read_text(encoding="utf-8").splitlines()
        try:
            head = index_lines.index(ADR_SECTION_HEADING)
        except ValueError as exc:
            raise NewDocError(f"{index_rel} 中未找到小节「{ADR_SECTION_HEADING}」，请手工登记") from exc
        insert_at = head + 1
        while insert_at < len(index_lines) and not index_lines[insert_at].strip():
            insert_at += 1
        index_lines.insert(insert_at, index_line)
        index_content = "\n".join(index_lines) + "\n"
    else:
        summary_text = _single_line(summary or "", "--summary 一句话摘要")
        folder = {
            "spec": "docs/delivery/specs",
            "plan": "docs/delivery/plans",
            "report": "docs/delivery/reports",
            "analysis": "docs/delivery/reports/analysis",
        }[doc_type]
        index_rel = {
            "spec": "docs/delivery/specs/README.md",
            "plan": "docs/delivery/plans/README.md",
            "report": "docs/delivery/reports/README.md",
            "analysis": "docs/delivery/reports/README.md",
        }[doc_type]
        doc_rel = f"{folder}/{date}-{topic}.md"
        related_links = _related_lines(repo_root, doc_rel, related or [])
        doc_content = _render_doc(doc_type, title, _header(date, status, related_links))

        index_path = repo_root / index_rel
        if not index_path.is_file():
            raise NewDocError(f"未找到索引：{index_rel}")
        index_text = index_path.read_text(encoding="utf-8")
        link = f"[{title}](<{_relative_link(index_rel, doc_rel)}>)"
        columns = _table_columns(index_text)
        if doc_type in ("report", "analysis"):
            if columns != 4:
                raise NewDocError(f"{index_rel} 表格应为 4 列（日期/报告/类型/摘要），实际 {columns} 列")
            row_kind = "调研" if doc_type == "analysis" else _single_line(kind, "--kind")
            index_line = f"| {date} | {link} | {row_kind} | {summary_text} |"
        else:
            if columns != 3:
                raise NewDocError(f"{index_rel} 表格应为 3 列（日期/文档/状态），实际 {columns} 列")
            index_line = f"| {date} | {link} | **{status}**：{summary_text} |"
        index_content = _insert_table_row(index_text, index_line, date, index_rel)

    if len(index_line) > check_docs.MAX_INDEX_ENTRY_CHARS:
        raise NewDocError(
            f"索引条目 {len(index_line)} 字符，超过上限 {check_docs.MAX_INDEX_ENTRY_CHARS}，请缩短摘要或标题"
        )
    if (repo_root / doc_rel).exists():
        raise NewDocError(f"目标文件已存在：{doc_rel}")
    return DocPlan(doc_rel, doc_content, index_rel, index_content, index_line)


def apply_plan(repo_root: Path, plan: DocPlan) -> None:
    doc_path = repo_root / plan.doc_rel
    if doc_path.exists():
        raise NewDocError(f"目标文件已存在：{plan.doc_rel}")
    doc_path.parent.mkdir(parents=True, exist_ok=True)
    doc_path.write_text(plan.doc_content, encoding="utf-8")
    (repo_root / plan.index_rel).write_text(plan.index_content, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="按文档规范生成新文档骨架并登记索引。")
    parser.add_argument("doc_type", choices=DOC_TYPES, help="文档类型")
    parser.add_argument("topic", help="文件名主题（中文，不含空格、冒号、斜杠和日期前缀）")
    parser.add_argument("--date", help="定稿日期 YYYY-MM-DD，默认今天")
    parser.add_argument("--title", help="正文 H1 与索引显示标题，默认等于主题，可含空格")
    parser.add_argument("--status", help="状态行，默认 spec/plan 为“草案”，adr 为“提议”")
    parser.add_argument("--summary", help="索引一句话摘要（spec/plan/report/analysis 必填）")
    parser.add_argument("--kind", default="验收", help="report 在索引中的类型列，默认“验收”")
    parser.add_argument("--related", action="append", default=[], help="关联文档的仓库相对路径，可重复")
    parser.add_argument("--dry-run", action="store_true", help="只预览，不写文件")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="仓库根目录（默认自动定位）")
    args = parser.parse_args(argv)

    repo_root = args.repo_root.resolve()
    try:
        plan = build_plan(
            repo_root,
            args.doc_type,
            args.topic,
            date=args.date,
            title=args.title,
            status=args.status,
            summary=args.summary,
            kind=args.kind,
            related=args.related,
        )
        if args.dry_run:
            print(f"[dry-run] 将创建：{plan.doc_rel}")
            print(f"[dry-run] 将登记到 {plan.index_rel}：{plan.index_line}")
            print("-" * 40)
            print(plan.doc_content)
            return 0
        apply_plan(repo_root, plan)
    except NewDocError as exc:
        print(f"new_doc: 错误：{exc}", file=sys.stderr)
        return 2

    print(f"new_doc: 已创建 {plan.doc_rel}")
    print(f"new_doc: 已登记 {plan.index_rel}")
    print("下一步：补全正文占位，然后运行 python3 -S scripts/check_docs.py")
    return 0


if __name__ == "__main__":
    sys.exit(main())
