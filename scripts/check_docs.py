"""项目文档规范自动校验脚本（纯 Python 标准库）。

对照 docs/engineering/standards/docs-guidelines.md 第 9 节，检查：
1. UTF-8 编码与替换字符（U+FFFD）
2. 相对 Markdown 链接与图片路径存在性（支持尖括号 <...> 语法），并禁止活跃文档使用 .md#L 行号锚点
3. 目录索引覆盖率（漏登）、同索引主条目重复登记，以及交付索引条目长度上限
4. 文档命名规范（日期前置、参考型无日期、ADR 编号、禁用忽略词/空格）
5. 文档基本形态（单个 H1 标题）、设计/计划状态行覆盖，以及活跃区已弃用/已替代文档提醒归档
6. 长期有效文档中代码/文档路径引用的存在性（含精确存量基线）

用法：
    python3 scripts/check_docs.py
    python3 scripts/check_docs.py --no-baseline
    python3 scripts/check_docs.py --repo-root /path/to/repo --json
"""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import unquote

REPO_ROOT = Path(__file__).resolve().parents[1]

# 始终纳入检查的 docs/ 以外核心文档（存在时扫描）。
EXTRA_DOC_PATHS: tuple[str, ...] = (
    "README.md",
    "AGENTS.md",
    ".github/copilot-instructions.md",
    ".github/pull_request_template.md",
    "backend-java/README.md",
    "contracts/python_capabilities/v1/README.md",
    "frontend/docs/screenshots/README.md",
    "tools/migration_parity/README.md",
)

# 扫描目录时跳过的构建/缓存目录。
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".venv",
        ".venvs",
        "node_modules",
        ".next",
        ".runtime",
        "__pycache__",
        ".pytest_cache",
        "dist",
        "build",
        "coverage",
    }
)

# 归档型目录下允许不带 YYYY-MM-DD- 前缀的滚动记录、模板与索引文件。
ARCHIVE_NAMING_EXEMPT_NAMES: frozenset[str] = frozenset(
    {
        "README.md",
        "集成测试记录.md",
        "组卷网真实站点E2E报告模板.md",
    }
)

# .gitignore 会静默忽略的关键词（大小写不敏感匹配）。
FORBIDDEN_FILENAME_TOKENS: tuple[str, ...] = (
    "draft",
    "temp",
    "wip",
    "sensitive",
)

# 目录索引对账配置：(索引文件路径, 管辖目录, 模式)
# 模式：
# - "direct": 仅管辖目录下的直接 .md 文件
# - "plans": 管辖顶层 .md + 直接子专题包内的 README.md
# - "reports": 管辖顶层 .md + analysis/ 下的 .md（不含 evidence/ 原始产物目录）
INDEX_SPECS: tuple[tuple[str, str, str], ...] = (
    ("docs/guides/README.md", "docs/guides", "direct"),
    ("docs/engineering/architecture/README.md", "docs/engineering/architecture", "direct"),
    ("docs/engineering/decisions/架构决策记录.md", "docs/engineering/decisions", "direct"),
    ("docs/engineering/standards/README.md", "docs/engineering/standards", "direct"),
    ("docs/engineering/standards/backend/index.md", "docs/engineering/standards/backend", "direct"),
    ("docs/engineering/standards/frontend/index.md", "docs/engineering/standards/frontend", "direct"),
    ("docs/delivery/specs/README.md", "docs/delivery/specs", "direct"),
    ("docs/delivery/plans/README.md", "docs/delivery/plans", "plans"),
    ("docs/delivery/reports/README.md", "docs/delivery/reports", "reports"),
)

# 交付目录精简索引集合与单条上限（防索引膨胀为长篇流水账）。
CONCISE_INDEX_FILES: frozenset[str] = frozenset(
    {
        "docs/delivery/specs/README.md",
        "docs/delivery/plans/README.md",
        "docs/delivery/reports/README.md",
    }
)
MAX_INDEX_ENTRY_CHARS = 280

# docs/README.md 目录地图必须指向的真实索引文件。
REQUIRED_ROOT_INDEX_TARGETS: tuple[str, ...] = (
    "docs/guides/README.md",
    "docs/engineering/README.md",
    "docs/engineering/standards/README.md",
    "docs/engineering/architecture/README.md",
    "docs/engineering/decisions/架构决策记录.md",
    "docs/delivery/README.md",
    "docs/delivery/specs/README.md",
    "docs/delivery/plans/README.md",
    "docs/delivery/reports/README.md",
    "docs/delivery/archive/README.md",
)

# 长期有效文档中有意保留的历史目录名、教训反例原文或运行时动态输出目录。
STALE_PATH_BASELINE: frozenset[tuple[str, str]] = frozenset(
    {
        # 架构 README 中记录的 2026-09-28 历史迁入来源目录名
        ("docs/engineering/architecture/README.md", "docs/architecture/"),
        ("docs/engineering/architecture/README.md", "docs/design/"),
        # 教训账本 L-0002 幽灵路径反例原文
        ("docs/教训账本.md", "docs/当前状态.md"),
    }
)

_LINK_RE = re.compile(r"!?\[([^\]]*)\]\(([^)\n]+)\)")
_PRIMARY_ENTRY_PREFIX_RE = re.compile(r"^\s*(?:[-*]\s+|\|\s*)(?:\*\*|__)?(?=\[)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_ADR_PREFIX_RE = re.compile(r"^\d{4}-")
_MD_LINE_ANCHOR_RE = re.compile(r"^L\d+(?:-L?\d+)?$", re.IGNORECASE)
_STATUS_LINE_RE = re.compile(
    r"^\s*(?:[-*>]\s*)?\*{0,2}(?:程序)?状态\*{0,2}\s*[：:]\s*\S+"
)
_DEPRECATED_STATUS_LINE_RE = re.compile(
    r"^\s*(?:[-*>]\s*)?\*{0,2}(?:程序)?状态\*{0,2}\s*[：:]\s*\*{0,2}"
    r"(?:已弃用|已废弃|已替代|已淘汰|已作废)(?:\*{0,2})(?:$|[\s（(，,。.;；/—\-])"
)
_TABLE_SEPARATOR_RE = re.compile(r"^\|\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?$")
_LIST_ENTRY_RE = re.compile(r"^\s*[-*]\s+")
_REPO_PATH_RE = re.compile(
    r"`((?:backend|frontend|backend-java|scripts|contracts|tools|docs|\.github)/"
    r"[A-Za-z0-9_.\-/\u4e00-\u9fff]+)`"
)
_PLACEHOLDER_TOKENS: tuple[str, ...] = (
    "<",
    ">",
    "*",
    "{",
    "}",
    "|",
    "…",
    "...",
    "YYYY",
    "xxx",
    "foo",
    "bar",
    "example",
    "my-",
)
_EXTERNAL_SCHEMES: tuple[str, ...] = (
    "http://",
    "https://",
    "mailto:",
    "tel:",
    "data:",
    "file://",
)


@dataclass(frozen=True)
class Finding:
    rule: str
    file: str
    line: int
    message: str


def _iter_docs_markdown(repo_root: Path) -> list[Path]:
    """收集 docs/ 下所有 Markdown 文件与 docs/ 外的核心工程文档。"""
    files: set[Path] = set()
    docs_dir = repo_root / "docs"
    if docs_dir.is_dir():
        for dirpath, dirnames, filenames in os.walk(docs_dir):
            dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
            for name in sorted(filenames):
                if name.endswith(".md"):
                    files.add(Path(dirpath) / name)

    for rel in EXTRA_DOC_PATHS:
        candidate = repo_root / rel
        if candidate.is_file():
            files.add(candidate)

    return sorted(files)


def _strip_fenced_lines(lines: list[str]) -> list[str]:
    """把 fenced code block（``` 或 ~~~）内容置空，保留原始行号。"""
    out: list[str] = []
    in_fence = False
    fence_marker = ""
    for line in lines:
        stripped = line.lstrip()
        if not in_fence:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = True
                fence_marker = stripped[:3]
                out.append("")
                continue
            out.append(line)
        else:
            if stripped.startswith(fence_marker):
                in_fence = False
                fence_marker = ""
            out.append("")
    return out


def _skip_frontmatter(lines: list[str]) -> int:
    """若文档以合法 YAML frontmatter 开头，返回其后首行的 0-based 索引。"""
    if not lines or lines[0].strip() != "---":
        return 0
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            return idx + 1
    return 0


def _parse_link_target(raw_target: str) -> tuple[str, str]:
    """解析 Markdown 链接目标，返回 (路径部分, 锚点部分)。"""
    tgt = raw_target.strip()
    if tgt.startswith("<") and ">" in tgt:
        tgt = tgt[1 : tgt.index(">")].strip()
    else:
        tgt = tgt.split(' "', 1)[0].strip()

    if "#" in tgt:
        path_part, anchor = tgt.split("#", 1)
    else:
        path_part, anchor = tgt, ""
    path_part = path_part.split("?", 1)[0]
    return path_part, anchor


def _extract_links_from_line(line: str) -> list[tuple[int, str, str, str]]:
    """从单行文本提取 Markdown 链接 (start_col, text, path_part, anchor)，跳过行内代码。"""
    sanitized = _INLINE_CODE_RE.sub(lambda m: " " * len(m.group(0)), line)
    results: list[tuple[int, str, str, str]] = []
    for m in _LINK_RE.finditer(sanitized):
        text = m.group(1)
        path_part, anchor = _parse_link_target(m.group(2))
        results.append((m.start(), text, path_part, anchor))
    return results


def _resolve_relative_path(doc_path: Path, raw_path: str, repo_root: Path) -> Path | None:
    """解析相对路径为规范化路径；外链、纯锚点或非路径模板返回 None。"""
    if not raw_path or raw_path.startswith(_EXTERNAL_SCHEMES) or raw_path.startswith("#"):
        return None
    if any(ch in raw_path for ch in ("*", "$", "{", "}", "|", "=>")):
        return None
    decoded = unquote(raw_path)
    resolved = Path(os.path.normpath(str(doc_path.parent / decoded)))
    try:
        resolved.resolve(strict=False)
    except OSError:
        return None
    return resolved


def _rel_posix(path: Path, repo_root: Path) -> str:
    return Path(os.path.relpath(path, repo_root)).as_posix()


def _is_long_term_doc(rel: str) -> bool:
    """判断是否属于长期有效文档（应保证代码/文档路径引用与现状一致）。"""
    if rel in EXTRA_DOC_PATHS:
        return True
    if rel in ("docs/README.md", "docs/教训账本.md"):
        return True
    if rel.startswith("docs/guides/"):
        return True
    if rel.startswith("docs/engineering/"):
        # 历史 ADR 正文按策略不改写；ADR 索引《架构决策记录.md》保留检查。
        if rel.startswith("docs/engineering/decisions/") and not rel.endswith("架构决策记录.md"):
            return False
        return True
    if rel in (
        "docs/delivery/README.md",
        "docs/delivery/specs/README.md",
        "docs/delivery/plans/README.md",
        "docs/delivery/reports/README.md",
    ):
        return True
    return False


def _collect_governed_docs(repo_root: Path, folder_rel: str, mode: str, index_rel: str) -> set[str]:
    """根据目录模式收集该索引必须覆盖的全部 Markdown 文档相对路径。"""
    folder = repo_root / folder_rel
    if not folder.is_dir():
        return set()

    governed: set[str] = set()
    if mode == "direct":
        for p in sorted(folder.glob("*.md")):
            rel = _rel_posix(p, repo_root)
            if rel != index_rel:
                governed.add(rel)
    elif mode == "plans":
        for p in sorted(folder.glob("*.md")):
            rel = _rel_posix(p, repo_root)
            if rel != index_rel:
                governed.add(rel)
        # 直接子目录作为专题包，其入口 README.md 须在 plans/README.md 登记。
        for sub in sorted(folder.iterdir()):
            if sub.is_dir() and sub.name not in EXCLUDED_DIR_NAMES:
                sub_readme = sub / "README.md"
                if sub_readme.is_file():
                    governed.add(_rel_posix(sub_readme, repo_root))
    elif mode == "reports":
        for p in sorted(folder.glob("*.md")):
            rel = _rel_posix(p, repo_root)
            if rel != index_rel:
                governed.add(rel)
        analysis_dir = folder / "analysis"
        if analysis_dir.is_dir():
            for p in sorted(analysis_dir.glob("*.md")):
                governed.add(_rel_posix(p, repo_root))
    return governed


def _is_archived_doc(rel: str) -> bool:
    """只读历史归档区（docs/delivery/archive/）仍校验编码与相对链接，免检活跃区命名与状态行。"""
    return rel.startswith("docs/delivery/archive/")


def _check_naming(rel: str) -> list[Finding]:
    """按 docs-guidelines 第 3、10 节校验活跃 docs/ 下的文件名。"""
    if not rel.startswith("docs/") or _is_archived_doc(rel):
        return []
    findings: list[Finding] = []
    name = Path(rel).name
    parent = Path(rel).parent.as_posix()

    if " " in name or ":" in name:
        findings.append(
            Finding("naming", rel, 1, f"文件名包含禁止字符（空格或冒号）：{name}")
        )

    lower_name = name.lower()
    for token in FORBIDDEN_FILENAME_TOKENS:
        if token in lower_name:
            findings.append(
                Finding(
                    "naming",
                    rel,
                    1,
                    f"文件名包含 .gitignore 静默忽略词 '{token}'：{name}",
                )
            )

    if parent in (
        "docs/delivery/specs",
        "docs/delivery/plans",
        "docs/delivery/reports",
        "docs/delivery/reports/analysis",
    ):
        if name not in ARCHIVE_NAMING_EXEMPT_NAMES and not _DATE_PREFIX_RE.match(name):
            findings.append(
                Finding(
                    "naming",
                    rel,
                    1,
                    f"归档型文档须使用 YYYY-MM-DD-主题.md 命名：{name}",
                )
            )
    elif parent == "docs/engineering/decisions":
        if name != "架构决策记录.md" and not _ADR_PREFIX_RE.match(name):
            findings.append(
                Finding(
                    "naming",
                    rel,
                    1,
                    f"ADR 文件须使用四位编号前缀（如 0010-标题.md）：{name}",
                )
            )
    elif parent == "docs/guides" or parent.startswith("docs/engineering/standards"):
        if _DATE_PREFIX_RE.match(name):
            findings.append(
                Finding(
                    "naming",
                    rel,
                    1,
                    f"参考型指南/规范不应带日期前缀：{name}",
                )
            )

    return findings


def _check_heading_and_status(
    rel: str,
    raw_lines: list[str],
) -> list[Finding]:
    """检查活跃 docs/ 文档首行单一 H1 标题与设计/计划状态行。"""
    if not rel.startswith("docs/") or _is_archived_doc(rel):
        return []
    findings: list[Finding] = []
    body_start = _skip_frontmatter(raw_lines)
    body_lines = raw_lines[body_start:]
    stripped_body = _strip_fenced_lines(body_lines)

    first_non_empty_idx: int | None = None
    first_non_empty = ""
    for offset, line in enumerate(stripped_body):
        if line.strip():
            first_non_empty_idx = body_start + offset + 1
            first_non_empty = line.strip()
            break

    if first_non_empty_idx is None or not first_non_empty.startswith("# "):
        findings.append(
            Finding(
                "heading",
                rel,
                first_non_empty_idx or 1,
                "文档正文应以单个 '# 标题' 开头",
            )
        )
    else:
        h1_lines = [
            body_start + idx + 1
            for idx, line in enumerate(stripped_body)
            if re.match(r"^#\s+\S", line)
        ]
        if len(h1_lines) > 1:
            findings.append(
                Finding(
                    "heading",
                    rel,
                    h1_lines[1],
                    f"正文出现多个一级标题（行号：{', '.join(str(x) for x in h1_lines)}）",
                )
            )

    parent = Path(rel).parent.as_posix()
    name = Path(rel).name
    if parent in ("docs/delivery/specs", "docs/delivery/plans") and name != "README.md":
        head_window = body_lines[:40]
        has_status = any(_STATUS_LINE_RE.match(line) for line in head_window)
        if not has_status:
            findings.append(
                Finding(
                    "missing_status",
                    rel,
                    body_start + 1,
                    "设计与计划文档须在标题下注明状态行（如 '- 状态：…'）",
                )
            )
        for offset, line in enumerate(head_window):
            if _DEPRECATED_STATUS_LINE_RE.match(line):
                findings.append(
                    Finding(
                        "active_deprecated",
                        rel,
                        body_start + offset + 1,
                        "状态已声明为弃用/替代/淘汰，应 git mv 迁入 docs/delivery/archive/ 并更新索引与链接",
                    )
                )
                break

    return findings


def _check_index_entry_length(rel: str, stripped_lines: list[str]) -> list[Finding]:
    """交付目录索引的表格行/列表条目不得超过 MAX_INDEX_ENTRY_CHARS 字符。"""
    if rel not in CONCISE_INDEX_FILES:
        return []
    findings: list[Finding] = []
    for lineno, line in enumerate(stripped_lines, 1):
        text = line.rstrip()
        is_table_row = text.startswith("|") and not _TABLE_SEPARATOR_RE.match(text)
        is_list_entry = bool(_LIST_ENTRY_RE.match(text))
        if not (is_table_row or is_list_entry):
            continue
        if len(text) > MAX_INDEX_ENTRY_CHARS:
            findings.append(
                Finding(
                    "index_entry_length",
                    rel,
                    lineno,
                    f"索引条目 {len(text)} 字符，超过上限 {MAX_INDEX_ENTRY_CHARS}；"
                    "只保留范围、终态与关键边界，细节写进正文",
                )
            )
    return findings


class _PathOracle:
    """按 Git 视角判断仓库内路径是否“存在”，避免结果依赖本机残留文件。

    - Git 可用时：已跟踪或未跟踪但未被忽略的文件（及其上级目录）视为存在；
      被 .gitignore 匹配的路径（如 backend/.env、node_modules、运行时 storage）属于
      本机生成产物，干净检出中必然缺失，视为无法校验而放行；其余一律视为不存在
      （例如只剩 __pycache__ 的历史空目录）。
    - 非 Git 仓库（如单元测试临时目录）或 git 不可用时，退回文件系统判断。
    """

    def __init__(self, repo_root: Path) -> None:
        self.repo_root = repo_root
        self._known: set[str] | None = None
        self._ignored_cache: dict[str, bool] = {}
        try:
            top = subprocess.run(
                ["git", "-C", str(repo_root), "rev-parse", "--show-toplevel"],
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            if Path(top).resolve() != repo_root:
                return
            listed = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
                capture_output=True,
                check=True,
            ).stdout.decode("utf-8", "surrogateescape")
            deleted = subprocess.run(
                ["git", "-C", str(repo_root), "ls-files", "-z", "--deleted"],
                capture_output=True,
                check=True,
            ).stdout.decode("utf-8", "surrogateescape")
        except (OSError, subprocess.CalledProcessError):
            return
        files = {p for p in listed.split("\0") if p} - {p for p in deleted.split("\0") if p}
        known: set[str] = set()
        for path in files:
            known.add(path)
            parent = path.rpartition("/")[0]
            while parent and parent not in known:
                known.add(parent)
                parent = parent.rpartition("/")[0]
        self._known = known

    def _is_ignored(self, rel: str) -> bool:
        if rel not in self._ignored_cache:
            # 仅匹配目录的规则（如 `node_modules/`）对不存在的路径无法判断其为目录；
            # 追加一个子路径探针，Git 会把其上级组件视为目录参与匹配。
            probe = f"{rel}/.check-docs-probe"
            try:
                result = subprocess.run(
                    ["git", "-C", str(self.repo_root), "check-ignore", "--no-index", rel, probe],
                    capture_output=True,
                )
                self._ignored_cache[rel] = result.returncode == 0
            except OSError:
                self._ignored_cache[rel] = False
        return self._ignored_cache[rel]

    def exists(self, path: Path) -> bool:
        if self._known is None:
            return path.exists()
        try:
            rel = Path(os.path.relpath(path, self.repo_root)).as_posix()
        except ValueError:
            return path.exists()
        if rel == "." or rel.startswith("../"):
            return path.exists()
        rel = rel.rstrip("/")
        return rel in self._known or self._is_ignored(rel)


def _check_stale_repo_paths(
    rel: str,
    doc_path: Path,
    stripped_lines: list[str],
    repo_root: Path,
    *,
    use_baseline: bool,
    hit_baseline: set[tuple[str, str]],
    oracle: _PathOracle,
) -> list[Finding]:
    """检查长期有效文档中反引号引用的仓库路径是否存在。"""
    if not _is_long_term_doc(rel):
        return []
    findings: list[Finding] = []
    for lineno, line in enumerate(stripped_lines, 1):
        for m in _REPO_PATH_RE.finditer(line):
            raw = m.group(1).rstrip(".,:;")
            if any(tok in raw for tok in _PLACEHOLDER_TOKENS):
                continue
            clean = raw.split(":", 1)[0].split("#", 1)[0]
            # 部署时生成的本地配置和输出目录不随 Git 分发。子路径仍逐项核查。
            if clean.rstrip("/") in {"backend/.env", "backend/storage", "frontend/test-results/screenshots"}:
                continue
            if oracle.exists(repo_root / clean):
                continue
            # 支持文档内指向当前目录子路径的写法（如 standards/README.md 引用 `backend/index.md`）。
            if oracle.exists(Path(os.path.normpath(doc_path.parent / clean))):
                continue
            key = (rel, clean)
            if use_baseline and key in STALE_PATH_BASELINE:
                hit_baseline.add(key)
                continue
            findings.append(
                Finding(
                    "stale_repo_path",
                    rel,
                    lineno,
                    f"引用了不存在的仓库路径：`{clean}`",
                )
            )
    return findings


def check_repository(
    repo_root: Path,
    *,
    use_baseline: bool = True,
) -> tuple[list[Finding], dict[str, int]]:
    """执行全量文档校验并返回 (问题列表, 统计摘要)。"""
    repo_root = repo_root.resolve()
    doc_files = _iter_docs_markdown(repo_root)
    oracle = _PathOracle(repo_root)
    findings: list[Finding] = []
    hit_stale_baseline: set[tuple[str, str]] = set()
    link_count = 0

    # 保存每个文件的解析链接，供索引对账复用。
    # value: list of (lineno, is_entry_first_link, resolved_rel_or_none, anchor)
    parsed_links_by_file: dict[str, list[tuple[int, bool, str | None, str]]] = defaultdict(list)

    for doc_path in doc_files:
        rel = _rel_posix(doc_path, repo_root)
        try:
            raw_text = doc_path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            findings.append(Finding("encoding", rel, 1, f"无法按 UTF-8 解码：{exc}"))
            continue

        raw_lines = raw_text.splitlines()
        for lineno, line in enumerate(raw_lines, 1):
            if "\ufffd" in line:
                findings.append(
                    Finding("encoding", rel, lineno, "包含非法替换字符 U+FFFD")
                )

        findings.extend(_check_naming(rel))
        findings.extend(_check_heading_and_status(rel, raw_lines))

        stripped_lines = _strip_fenced_lines(raw_lines)
        findings.extend(_check_index_entry_length(rel, stripped_lines))
        check_line_anchor = not _is_archived_doc(rel)

        # 相对链接校验 + 收集索引链接信息
        for lineno, line in enumerate(stripped_lines, 1):
            links = _extract_links_from_line(line)
            if not links:
                continue
            prefix_match = _PRIMARY_ENTRY_PREFIX_RE.match(line)
            primary_col = prefix_match.end() if prefix_match else -1
            for start_col, _text, path_part, anchor in links:
                resolved = _resolve_relative_path(doc_path, path_part, repo_root)
                if resolved is None:
                    continue
                link_count += 1
                if (
                    check_line_anchor
                    and path_part.lower().endswith(".md")
                    and _MD_LINE_ANCHOR_RE.match(anchor)
                ):
                    findings.append(
                        Finding(
                            "md_line_anchor",
                            rel,
                            lineno,
                            f"Markdown 链接使用了易漂移的行号锚点：{path_part}#{anchor}；改用章节标题锚点",
                        )
                    )
                is_primary = primary_col != -1 and start_col == primary_col
                if not oracle.exists(resolved):
                    findings.append(
                        Finding(
                            "relative_link",
                            rel,
                            lineno,
                            f"相对链接目标不存在：{path_part}（解析为 {_rel_posix(resolved, repo_root)}）",
                        )
                    )
                    parsed_links_by_file[rel].append((lineno, is_primary, None, anchor))
                else:
                    parsed_links_by_file[rel].append(
                        (
                            lineno,
                            is_primary,
                            _rel_posix(resolved, repo_root),
                            anchor,
                        )
                    )

        findings.extend(
            _check_stale_repo_paths(
                rel,
                doc_path,
                stripped_lines,
                repo_root,
                use_baseline=use_baseline,
                hit_baseline=hit_stale_baseline,
                oracle=oracle,
            )
        )

    # 校验 docs/README.md 目录地图包含全部必需索引
    docs_root_readme = "docs/README.md"
    if (repo_root / docs_root_readme).is_file():
        root_targets = {
            target
            for (_ln, _first, target, _anchor) in parsed_links_by_file.get(docs_root_readme, [])
            if target is not None
        }
        for req_idx in REQUIRED_ROOT_INDEX_TARGETS:
            if (repo_root / req_idx).is_file() and req_idx not in root_targets:
                findings.append(
                    Finding(
                        "index_missing",
                        docs_root_readme,
                        1,
                        f"docs/README.md 未登记目录索引：{req_idx}",
                    )
                )

    # 各叶子目录索引双向对账（漏登 + 重复主条目登记）
    for index_rel, folder_rel, mode in INDEX_SPECS:
        index_path = repo_root / index_rel
        if not index_path.is_file():
            continue
        governed = _collect_governed_docs(repo_root, folder_rel, mode, index_rel)
        entries = parsed_links_by_file.get(index_rel, [])

        linked_targets = {target for (_ln, _first, target, _anchor) in entries if target is not None}
        for missing_doc in sorted(governed - linked_targets):
            findings.append(
                Finding(
                    "index_missing",
                    index_rel,
                    1,
                    f"索引漏登文档：{missing_doc}",
                )
            )

        seen_primary: dict[tuple[str, str], int] = {}
        for lineno, is_first, target, anchor in entries:
            if not is_first or target is None or target not in governed:
                continue
            key = (target, anchor)
            if key in seen_primary:
                anchor_note = f"#{anchor}" if anchor else ""
                findings.append(
                    Finding(
                        "index_duplicate",
                        index_rel,
                        lineno,
                        f"索引重复登记同一文档：{target}{anchor_note}（首次出现在第 {seen_primary[key]} 行）",
                    )
                )
            else:
                seen_primary[key] = lineno

    stats = {
        "files_checked": len(doc_files),
        "relative_links_checked": link_count,
        "findings": len(findings),
        "stale_baseline_hits": len(hit_stale_baseline),
    }
    return findings, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验项目文档规范（链接、索引、命名、编码与路径）。")
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=REPO_ROOT,
        help="仓库根目录路径（默认自动定位）",
    )
    parser.add_argument(
        "--no-baseline",
        action="store_true",
        help="忽略存量豁免基线，暴露全部历史待清理项",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="以 JSON 格式输出结果",
    )
    args = parser.parse_args(argv)

    findings, stats = check_repository(args.repo_root, use_baseline=not args.no_baseline)

    if args.as_json:
        print(
            json.dumps(
                {
                    "status": "PASS" if not findings else "FAIL",
                    "stats": stats,
                    "findings": [asdict(f) for f in findings],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        if not findings:
            print(
                f"check_docs: PASS ({stats['files_checked']} files, "
                f"{stats['relative_links_checked']} relative links, 0 findings)"
            )
        else:
            print(
                f"check_docs: FAIL ({stats['findings']} findings across "
                f"{stats['files_checked']} files)"
            )
            for item in findings:
                print(f"  [{item.rule}] {item.file}:{item.line}: {item.message}")

    return 0 if not findings else 1


if __name__ == "__main__":
    sys.exit(main())
