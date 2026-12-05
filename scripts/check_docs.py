"""项目文档规范自动校验脚本（纯 Python 标准库）。

对照 docs/engineering/standards/docs-guidelines.md 第 9 节，检查：
1. UTF-8 编码与替换字符（U+FFFD）
2. 相对 Markdown 链接与图片路径存在性（支持尖括号 <...> 语法）
3. 目录索引覆盖率（漏登）与同索引主条目重复登记
4. 文档命名规范（日期前置、参考型无日期、ADR 编号、禁用忽略词/空格）
5. 文档基本形态（单个 H1 标题）与设计/计划状态行覆盖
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
)

# 2026-10-05 及之前的历史存量设计/计划（未写状态行，按 docs-guidelines 第 4 节下次实质更新时补）。
LEGACY_MISSING_STATUS_BASELINE: frozenset[str] = frozenset(
    {
        "docs/delivery/specs/2026-07-01-通用题目结构化引擎设计.md",
        "docs/delivery/specs/2026-07-11-组卷网refresh草稿自动匹配设计.md",
        "docs/delivery/specs/2026-07-11-组卷网导入去重与容错增强设计.md",
        "docs/delivery/specs/2026-07-11-组卷网题目内容查重研究.md",
        "docs/delivery/specs/2026-07-14-共享题库V1后续加固清单.md",
        "docs/delivery/specs/2026-09-14-模型服务与引用处理流程优化方案.md",
        "docs/delivery/plans/2026-06-16-前端增强计划.md",
        "docs/delivery/plans/2026-07-12-共享题库基础实施计划.md",
        "docs/delivery/plans/2026-07-12-共享题库导入后端实施计划.md",
        "docs/delivery/plans/2026-07-12-共享题库运营控制台前端实施计划.md",
        "docs/delivery/plans/2026-07-14-共享题库导入重构V1执行规则.md",
        "docs/delivery/plans/2026-07-17-共享题库Mac原生开发环境计划.md",
        "docs/delivery/plans/2026-07-17-共享题库V1运行目标账本.md",
        "docs/delivery/plans/2026-07-17-共享题库V1运行闭环验收计划.md",
        "docs/delivery/plans/2026-07-17-共享题库受限组卷网导入计划.md",
        "docs/delivery/plans/2026-07-17-共享题库同源API接入计划.md",
        "docs/delivery/plans/2026-07-17-共享题库运行时Embedding初始化计划.md",
        "docs/delivery/plans/2026-09-07-模型服务中心LLM纳管与切题计划.md",
        "docs/delivery/plans/2026-09-07-模型服务中心一致性与安全向量沙盒计划.md",
        "docs/delivery/plans/2026-09-07-模型服务中心调用监控与审计大盘计划.md",
        "docs/delivery/plans/2026-09-23-Java后端迁移计划.md",
        "docs/delivery/plans/2026-10-05-组卷网批次两阶段串行导入.md",
    }
)

# 长期有效文档中已核实的历史旧路径说明或待第二批清理的存量漂移路径。
# 按 (文档相对路径, 被引用路径) 精确登记：同一文件新增其他失效路径仍会被立即拦截；
# 第二批清债完成后应同步删减本清单。
STALE_PATH_BASELINE: frozenset[tuple[str, str]] = frozenset(
    {
        # 目录 README 中记录的 2026-09-28 历史迁移来源目录名（有意保留作历史对照）
        ("docs/delivery/README.md", "docs/design/"),
        ("docs/delivery/plans/README.md", "docs/planning/"),
        ("docs/delivery/plans/README.md", "docs/roadmap/"),
        ("docs/delivery/plans/README.md", "docs/runs/"),
        ("docs/delivery/reports/README.md", "docs/reviews/"),
        ("docs/delivery/specs/README.md", "docs/planning/"),
        ("docs/engineering/architecture/README.md", "docs/architecture/"),
        ("docs/engineering/architecture/README.md", "docs/design/"),
        # 教训账本 L-0002 反例原文及历史目录说明
        ("docs/教训账本.md", "docs/reports/"),
        ("docs/教训账本.md", "docs/当前状态.md"),
        # 运行时动态生成的 gitignored 截图输出目录
        ("frontend/docs/screenshots/README.md", "frontend/test-results/screenshots/"),
        # 待第二批清理的存量代码漂移（架构快照与旧组卷网验证指南）
        (
            "docs/engineering/architecture/2026-06-26-代码结构重构后目录说明与模块边界.md",
            "backend/app/api/drafts.py",
        ),
        (
            "docs/engineering/architecture/2026-06-26-代码结构重构后目录说明与模块边界.md",
            "backend/app/api/files.py",
        ),
        (
            "docs/engineering/architecture/2026-06-26-代码结构重构后目录说明与模块边界.md",
            "backend/app/pipeline/llm_splitter.py",
        ),
        (
            "docs/engineering/architecture/2026-06-26-代码结构重构后目录说明与模块边界.md",
            "backend/app/services/classification_service.py",
        ),
        (
            "docs/engineering/architecture/2026-06-26-代码结构重构后目录说明与模块边界.md",
            "frontend/src/components/ImportStagePage.tsx",
        ),
        (
            "docs/engineering/architecture/2026-06-26-代码结构重构后目录说明与模块边界.md",
            "frontend/src/features/import-stage/",
        ),
        ("docs/guides/组卷网导入验证指南.md", "docs/reports/"),
    }
)

_LINK_RE = re.compile(r"!?\[([^\]]*)\]\(([^)\n]+)\)")
_PRIMARY_ENTRY_PREFIX_RE = re.compile(r"^\s*(?:[-*]\s+|\|\s*)(?:\*\*|__)?(?=\[)")
_INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
_DATE_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}-")
_ADR_PREFIX_RE = re.compile(r"^\d{4}-")
_STATUS_LINE_RE = re.compile(
    r"^\s*(?:[-*>]\s*)?\*{0,2}(?:程序)?状态\*{0,2}\s*[：:]\s*\S+"
)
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


def _check_naming(rel: str) -> list[Finding]:
    """按 docs-guidelines 第 3、10 节校验 docs/ 下的文件名。"""
    if not rel.startswith("docs/"):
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
    *,
    use_baseline: bool,
) -> list[Finding]:
    """检查 docs/ 文档首行单一 H1 标题与设计/计划状态行。"""
    if not rel.startswith("docs/"):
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
            if not (use_baseline and rel in LEGACY_MISSING_STATUS_BASELINE):
                findings.append(
                    Finding(
                        "missing_status",
                        rel,
                        body_start + 1,
                        "设计与计划文档须在标题下注明状态行（如 '- 状态：…'）",
                    )
                )

    return findings


def _check_stale_repo_paths(
    rel: str,
    doc_path: Path,
    stripped_lines: list[str],
    repo_root: Path,
    *,
    use_baseline: bool,
    hit_baseline: set[tuple[str, str]],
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
            if (repo_root / clean).exists():
                continue
            # 支持文档内指向当前目录子路径的写法（如 standards/README.md 引用 `backend/index.md`）。
            if (doc_path.parent / clean).exists():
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
        findings.extend(_check_heading_and_status(rel, raw_lines, use_baseline=use_baseline))

        stripped_lines = _strip_fenced_lines(raw_lines)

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
                is_primary = primary_col != -1 and start_col == primary_col
                if not resolved.exists():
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
