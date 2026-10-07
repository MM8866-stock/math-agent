"""仓库发布前敏感文件与明文密钥预检。

输出只含规则名与路径，不回显匹配内容或密钥值。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import parse_qsl, urlsplit


REPO_ROOT = Path(__file__).resolve().parents[1]

# 禁止被 Git 跟踪的敏感文件名（basename 精确匹配）。
_FORBIDDEN_BASENAMES = frozenset(
    {
        ".env",
        ".env.runtime",
        ".env.local",
        ".env.production",
        "id_rsa",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
    }
)

# 允许被 Git 跟踪的示例/占位文件 basename 后缀；内容仍需扫描真实秘密。
_ALLOWED_EXAMPLE_SUFFIXES = (
    ".example",
    ".sample",
    ".template",
)

# 私钥头：只报告规则与路径。
_PRIVATE_KEY_HEADER = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |ENCRYPTED )?PRIVATE KEY-----"
)

# 常见真实 Token 形态；fixture/假值用更短或不匹配前缀绕过。
_TOKEN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "github_pat",
        re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "github_oauth",
        re.compile(r"\bgho_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "github_user_token",
        re.compile(r"\bghu_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "github_server_token",
        re.compile(r"\bghs_[A-Za-z0-9]{20,}\b"),
    ),
    (
        "github_fine_grained",
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    ),
    (
        "openai_live_key",
        re.compile(r"\bsk-live-[A-Za-z0-9_\-]{16,}\b"),
    ),
    (
        "openai_proj_key",
        re.compile(r"\bsk-proj-[A-Za-z0-9_\-]{16,}\b"),
    ),
    (
        "openai_generic_key",
        re.compile(r"\bsk-[A-Za-z0-9]{32,}\b"),
    ),
    (
        "aws_access_key_id",
        re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    ),
    (
        "slack_bot_token",
        re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"),
    ),
)

# shell/env 赋值形态：仅大写键 + KEY=value（无空格），避免 api_key= 等源码 kwargs。
_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?m)^[ \t]*(?:export[ \t]+)?(?P<key>"
    r"MINERU_TOKEN|SILICONFLOW_API_KEY|LLM_ANALYZER_API_KEY|"
    r"MODEL_SECRET_ENCRYPTION_KEY|JWT_SECRET|POSTGRES_PASSWORD|"
    r"DATABASE_URL(?:_ASYNC|_SYNC)?|REDIS_URL|API_KEY|AUTH_TOKEN|"
    r"ACCESS_TOKEN|SECRET_KEY|PRIVATE_KEY"
    r")=(?P<value>.+?)\s*$"
)

_SENSITIVE_YAML_ASSIGNMENT = re.compile(
    r"(?m)^[ \t]*(?:-[ \t]+)?[\"']?(?P<key>"
    r"MINERU_TOKEN|SILICONFLOW_API_KEY|LLM_ANALYZER_API_KEY|"
    r"MODEL_SECRET_ENCRYPTION_KEY|JWT_SECRET|POSTGRES_PASSWORD|"
    r"DATABASE_URL(?:_ASYNC|_SYNC)?|REDIS_URL|API_KEY|AUTH_TOKEN|"
    r"ACCESS_TOKEN|SECRET_KEY|PRIVATE_KEY"
    r")[\"']?[ \t]*:[ \t]*(?P<value>[^\r\n]+?)\s*$"
)

# 仅在 env/shell 配置类路径上检查敏感赋值；源码与文档用 Token/私钥规则覆盖。
_ASSIGNMENT_SCAN_SUFFIXES = frozenset(
    {
        ".env",
        ".sh",
        ".bash",
        ".zsh",
        ".ps1",
        ".conf",
        ".cfg",
        ".ini",
        ".properties",
    }
)
_ASSIGNMENT_SCAN_NAMES = frozenset(
    {
        ".env",
        ".env.runtime",
        ".env.local",
        ".env.production",
        ".env.development",
        ".env.test",
    }
)

# 明确允许的占位值（小写比较）。
_PLACEHOLDER_VALUES = frozenset(
    {
        "",
        '""',
        "''",
        "changeme",
        "change-me",
        "replace-me",
        "your-token-here",
        "your_api_key_here",
        "todo",
        "tbd",
        "none",
        "null",
        "example",
        "example-value",
        "fixture",
        "fixture-value",
        "dummy",
        "placeholder",
        "not-a-secret",
        "not-configured",
    }
)

_PLACEHOLDER_PREFIXES = (
    "fixture-",
    "example-",
    "dummy-",
    "placeholder-",
    "test-",
    "sample-",
    "your-",
    "replace-",
    "replace_with_",
    "xxx",
    "<",
)

_TEXT_SUFFIXES = frozenset(
    {
        "",
        ".py",
        ".pyi",
        ".ts",
        ".tsx",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".json",
        ".yml",
        ".yaml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".md",
        ".txt",
        ".sh",
        ".bash",
        ".zsh",
        ".env",
        ".example",
        ".sample",
        ".template",
        ".sql",
        ".css",
        ".scss",
        ".html",
        ".xml",
        ".svg",
        ".plist",
        ".service",
        ".ps1",
        ".dockerfile",
    }
)

_SKIP_DIR_PARTS = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        ".next",
        "dist",
        "build",
        "coverage",
        "playwright-report",
        "test-results",
        ".venvs",
    }
)


@dataclass(frozen=True)
class Finding:
    """一条预检发现：命中的规则名与被跟踪文件路径。"""
    rule: str
    path: str


def _is_allowed_example_name(name: str) -> bool:
    lowered = name.lower()
    return any(lowered.endswith(suffix) for suffix in _ALLOWED_EXAMPLE_SUFFIXES)


def _is_placeholder_value(raw_value: str, *, _depth: int = 0) -> bool:
    value = raw_value.strip()
    if not value:
        return True
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        value = value[1:-1].strip()
    if not value:
        return True
    lowered = value.lower()
    if lowered in _PLACEHOLDER_VALUES:
        return True
    if _depth < 4 and _is_safe_env_parameter_reference(value, depth=_depth):
        return True
    if any(lowered.startswith(prefix) for prefix in _PLACEHOLDER_PREFIXES):
        return True
    if any(
        marker in lowered
        for marker in ("replace-with-", "test-password", "change-me")
    ):
        return True
    # 纯占位星号/点号。
    if re.fullmatch(r"[*.•·\-_]{3,}", value):
        return True
    return False


def _is_safe_env_parameter_reference(value: str, *, depth: int) -> bool:
    """Validate shell ``${...}`` references without trusting fallback literals."""

    if not (value.startswith("${") and value.endswith("}")):
        return False
    body = value[2:-1]
    variable_match = re.match(r"[A-Za-z_][A-Za-z0-9_]*", body)
    if variable_match is None:
        return False
    remainder = body[variable_match.end() :]
    if not remainder:
        return True
    # Required-value assertions do not embed a credential fallback.
    if remainder.startswith((":?", "?")):
        return True
    for operator in (":-", "-", ":=", "=", ":+", "+"):
        if remainder.startswith(operator):
            fallback = remainder[len(operator) :]
            return _is_placeholder_value(fallback, _depth=depth + 1)
    return False


# 连接串里口令**整体**是 ${...} 引用时，值里没有字面口令，不该按敏感赋值报。
# 只认「口令位置恰好是一个引用」这一种形态；字面口令（含查询串里的）仍然照报。
_REFERENCE = r"\$\{[A-Za-z_][A-Za-z0-9_]*(?::[?=+\-][^{}]*)?\}"
_URL_WITH_REFERENCED_PASSWORD = re.compile(
    r"^[A-Za-z][A-Za-z0-9+.\-]*://[^:/@\s]*:(?P<password>" + _REFERENCE + r")@(?P<rest>\S+)$"
)
_QUERY_CREDENTIAL_KEYS = frozenset(
    {
        "password", "passwd", "pwd", "username", "user",
        "api_key", "apikey", "auth_token", "access_token",
        "secret_key", "private_key", "token", "secret",
    }
)


def _is_safe_connection_url(raw_value: str) -> bool:
    """判断连接串是否不含字面口令：口令与查询串里的凭据都必须整体是占位符。"""

    value = raw_value.strip()
    if (value.startswith('"') and value.endswith('"')) or (
        value.startswith("'") and value.endswith("'")
    ):
        value = value[1:-1].strip()
    match = _URL_WITH_REFERENCED_PASSWORD.match(value)
    if match is None:
        return False
    # ${PW:-literal} 这种带字面兜底的引用不算占位符，仍会被拒。
    if not _is_placeholder_value(match.group("password")):
        return False
    rest = match.group("rest")
    if "?" not in rest:
        return True
    for item in rest.split("?", 1)[1].split("&"):
        name, _, raw = item.partition("=")
        if name.strip().lower() in _QUERY_CREDENTIAL_KEYS and not _is_placeholder_value(raw):
            return False
    return True


def _is_safe_sensitive_assignment(key: str, raw_value: str) -> bool:
    """Allow non-secret connection URLs while still requiring credential placeholders."""

    if _is_placeholder_value(raw_value):
        return True
    if key.startswith("DATABASE_URL"):
        return _is_safe_connection_url(raw_value)
    if key == "REDIS_URL":
        value = raw_value.strip().strip("\"'")
        try:
            parsed = urlsplit(value)
        except ValueError:
            return False
        if parsed.username is not None or parsed.password is not None:
            return False
        for query_key, query_value in parse_qsl(
            parsed.query,
            keep_blank_values=True,
        ):
            is_credential = query_key.lower() in {"password", "username"}
            if is_credential and not _is_placeholder_value(query_value):
                return False
        return True
    return False


def _should_scan_assignments(path: Path) -> bool:
    name = path.name.lower()
    if name in _ASSIGNMENT_SCAN_NAMES:
        return True
    if name.startswith(".env."):
        return True
    if name.endswith(".env") or name.endswith(".env.local"):
        return True
    suffix = path.suffix.lower()
    if suffix in _ASSIGNMENT_SCAN_SUFFIXES:
        return True
    # 例如 local.env.txt、compose 旁的 secrets.env.txt
    if ".env." in name or name.endswith(".env.txt"):
        return True
    return False


def _should_scan_content(path: Path) -> bool:
    name = path.name.lower()
    suffix = path.suffix.lower()
    if suffix in _TEXT_SUFFIXES or name in {".env", ".env.runtime", "dockerfile"}:
        return True
    if name.startswith("dockerfile"):
        return True
    # 无后缀脚本/配置常见于 hooks。
    if suffix == "" and path.is_file():
        return True
    return False


def _relative_posix(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return path.as_posix()


def _list_tracked_paths(root: Path) -> list[Path]:
    completed = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        check=True,
        capture_output=True,
    )
    raw = completed.stdout.split(b"\0")
    paths: list[Path] = []
    for item in raw:
        if not item:
            continue
        try:
            text = item.decode("utf-8")
        except UnicodeDecodeError:
            continue
        paths.append(root / text)
    return paths


def _scan_forbidden_basename(path: Path, root: Path) -> list[Finding]:
    if path.name in _FORBIDDEN_BASENAMES and not _is_allowed_example_name(path.name):
        return [
            Finding(
                rule="forbidden_tracked_basename",
                path=_relative_posix(path, root),
            )
        ]
    return []


def _scan_file_content(path: Path, root: Path) -> list[Finding]:
    if not _should_scan_content(path):
        return []
    try:
        # 限制体积，避免误读大二进制。
        if path.stat().st_size > 2 * 1024 * 1024:
            return []
        content = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return []

    findings: list[Finding] = []
    relative = _relative_posix(path, root)

    if _PRIVATE_KEY_HEADER.search(content):
        findings.append(Finding(rule="private_key_header", path=relative))

    for rule_name, pattern in _TOKEN_PATTERNS:
        if pattern.search(content):
            findings.append(Finding(rule=rule_name, path=relative))

    if _should_scan_assignments(path):
        for match in _SENSITIVE_ASSIGNMENT.finditer(content):
            value = match.group("value")
            if _is_safe_sensitive_assignment(match.group("key"), value):
                continue
            findings.append(
                Finding(rule="sensitive_assignment_with_value", path=relative)
            )
            # 同一文件同类问题只报一次，避免噪声。
            break

    if path.suffix.lower() in {".yml", ".yaml"}:
        for match in _SENSITIVE_YAML_ASSIGNMENT.finditer(content):
            if _is_safe_sensitive_assignment(match.group("key"), match.group("value")):
                continue
            findings.append(
                Finding(rule="sensitive_assignment_with_value", path=relative)
            )
            break

    return findings


def collect_findings(
    root: Path,
    *,
    paths: list[Path] | None = None,
) -> list[Finding]:
    """扫描仓库路径，返回稳定排序的 Finding 列表。"""

    candidates = paths if paths is not None else _list_tracked_paths(root)
    findings: list[Finding] = []
    for path in candidates:
        if not path.is_file():
            continue
        if any(part in _SKIP_DIR_PARTS for part in path.parts):
            continue
        findings.extend(_scan_forbidden_basename(path, root))
        findings.extend(_scan_file_content(path, root))

    # 去重并稳定排序。
    unique = sorted({(item.rule, item.path) for item in findings})
    return [Finding(rule=rule, path=path) for rule, path in unique]


def format_report(findings: list[Finding]) -> str:
    """把发现列表格式化成 PASS/FAIL 摘要文本，只含规则名与路径。"""
    if not findings:
        return "repository_preflight: PASS (0 findings)\n"
    lines = [f"repository_preflight: FAIL ({len(findings)} findings)"]
    for finding in findings:
        lines.append(f"{finding.rule}\t{finding.path}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    """解析 --root 参数，扫描仓库并输出报告；有发现返回 1，否则返回 0。"""
    parser = argparse.ArgumentParser(
        description="Scan tracked files for secrets without printing match values."
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=REPO_ROOT,
        help="Repository root (default: parent of scripts/).",
    )
    args = parser.parse_args(argv)
    root = args.root.resolve()
    findings = collect_findings(root)
    sys.stdout.write(format_report(findings))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
