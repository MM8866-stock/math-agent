"""前后端跨栈错误码契约与迁移单头快速预检（仅依赖 Python 标准库）。

用于在 CI 最前置轻量阶段（无需安装第三方依赖、即使跳过单端重任务也必跑）秒级拦截：
1. 后端 ErrorCode 与 _ERROR_HTTP_STATUS 映射不一致；
2. 前端错误文案表或错误码判断引用了后端不存在的业务/阶段错误码；
3. Alembic 迁移版本出现多头分叉或断链。
"""

from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
from pathlib import Path
import re
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

# 前端传输层自有错误码（如 Axios 请求取消），非后端业务错误码。
_ALLOWED_CLIENT_TRANSPORT_CODES = frozenset({"ERR_CANCELED"})

_FE_MESSAGES_BLOCK_RE = re.compile(
    r"const messages:\s*Record<string,\s*string>\s*=\s*\{(?P<body>.*?)\n\}",
    re.DOTALL,
)
_FE_MESSAGE_KEY_RE = re.compile(r"^\s*([A-Z][A-Z0-9_]+)\s*:", re.MULTILINE)
_FE_CODE_COMPARE_RE = re.compile(
    r"(?:detail\??\.code|error\.code|composerErrorCode\(error\)|\bcode)\s*===\s*'([A-Z][A-Z0-9_]+)'"
)
_UPPER_CODE_LITERAL_RE = re.compile(r"^[A-Z][A-Z0-9_]{2,}$")


@dataclass(frozen=True)
class ContractFinding:
    rule: str
    path: str
    detail: str


def _extract_error_codes_and_http_map(errors_py: Path) -> tuple[set[str], set[str]]:
    tree = ast.parse(errors_py.read_text(encoding="utf-8"), filename=str(errors_py))
    enum_codes: set[str] = set()
    mapped_codes: set[str] = set()

    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "ErrorCode":
            for item in node.body:
                if (
                    isinstance(item, ast.Assign)
                    and isinstance(item.value, ast.Constant)
                    and isinstance(item.value.value, str)
                ):
                    for target in item.targets:
                        if isinstance(target, ast.Name):
                            enum_codes.add(item.value.value)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == "_ERROR_HTTP_STATUS" for t in targets):
                dict_node = node.value
                if isinstance(dict_node, ast.Dict):
                    for key in dict_node.keys:
                        if (
                            isinstance(key, ast.Attribute)
                            and isinstance(key.value, ast.Name)
                            and key.value.id == "ErrorCode"
                        ):
                            mapped_codes.add(key.attr)
                        elif isinstance(key, ast.Constant) and isinstance(key.value, str):
                            mapped_codes.add(key.value)
    return enum_codes, mapped_codes


def _extract_backend_stage_error_codes(stages_dir: Path) -> set[str]:
    if not stages_dir.is_dir():
        return set()
    codes: set[str] = set()
    for py_file in sorted(stages_dir.rglob("*.py")):
        try:
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                if _UPPER_CODE_LITERAL_RE.fullmatch(node.value):
                    codes.add(node.value)
    return codes


def check_contracts(root: Path) -> list[ContractFinding]:
    findings: list[ContractFinding] = []
    errors_py = root / "backend" / "app" / "utils" / "errors.py"
    fe_errors_ts = root / "frontend" / "src" / "lib" / "view-models" / "errors.ts"
    fe_src_dir = root / "frontend" / "src"
    stages_dir = root / "backend" / "app" / "services" / "imports" / "stages"
    versions_dir = root / "backend" / "alembic" / "versions"

    if not errors_py.is_file():
        findings.append(ContractFinding("missing_backend_errors", "backend/app/utils/errors.py", "文件不存在"))
        return findings

    enum_codes, mapped_codes = _extract_error_codes_and_http_map(errors_py)
    if mapped_codes:
        missing_http = sorted(enum_codes - mapped_codes)
        extra_http = sorted(mapped_codes - enum_codes)
        if missing_http:
            findings.append(
                ContractFinding(
                    "unmapped_error_code",
                    "backend/app/utils/errors.py",
                    f"缺少 HTTP 状态映射: {', '.join(missing_http)}",
                )
            )
        if extra_http:
            findings.append(
                ContractFinding(
                    "extra_http_status_key",
                    "backend/app/utils/errors.py",
                    f"多余的 HTTP 状态映射: {', '.join(extra_http)}",
                )
            )

    if fe_errors_ts.is_file():
        source = fe_errors_ts.read_text(encoding="utf-8")
        match = _FE_MESSAGES_BLOCK_RE.search(source)
        if match is None:
            findings.append(
                ContractFinding(
                    "missing_fe_messages_map",
                    "frontend/src/lib/view-models/errors.ts",
                    "未能解析 messages 错误码映射表",
                )
            )
        else:
            fe_msg_codes = set(_FE_MESSAGE_KEY_RE.findall(match.group("body")))
            unknown_msg_codes = sorted(fe_msg_codes - enum_codes)
            if unknown_msg_codes:
                findings.append(
                    ContractFinding(
                        "unknown_fe_error_code",
                        "frontend/src/lib/view-models/errors.ts",
                        f"引用了后端不存在的 ErrorCode: {', '.join(unknown_msg_codes)}",
                    )
                )

    stage_codes = _extract_backend_stage_error_codes(stages_dir)
    valid_all_codes = enum_codes | stage_codes | set(_ALLOWED_CLIENT_TRANSPORT_CODES)
    if fe_src_dir.is_dir():
        for ts_file in sorted(fe_src_dir.rglob("*.ts*")):
            if not ts_file.is_file():
                continue
            text = ts_file.read_text(encoding="utf-8")
            compared = set(_FE_CODE_COMPARE_RE.findall(text))
            unknown_compared = sorted(compared - valid_all_codes)
            if unknown_compared:
                rel = ts_file.relative_to(root).as_posix()
                findings.append(
                    ContractFinding(
                        "unknown_fe_compared_code",
                        rel,
                        f"判断了后端未定义的错误码: {', '.join(unknown_compared)}",
                    )
                )

    if versions_dir.is_dir():
        revisions: set[str] = set()
        referenced_downs: set[str] = set()
        for mig_file in sorted(versions_dir.glob("*.py")):
            tree = ast.parse(mig_file.read_text(encoding="utf-8"), filename=str(mig_file))
            rev: str | None = None
            down: object = None
            for node in tree.body:
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if isinstance(target, ast.Name) and target.id == "revision":
                            rev = ast.literal_eval(node.value)
                        elif isinstance(target, ast.Name) and target.id == "down_revision":
                            down = ast.literal_eval(node.value)
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                    if node.target.id == "revision" and node.value is not None:
                        rev = ast.literal_eval(node.value)
                    elif node.target.id == "down_revision" and node.value is not None:
                        down = ast.literal_eval(node.value)
            if rev is None:
                findings.append(
                    ContractFinding(
                        "migration_missing_revision",
                        mig_file.relative_to(root).as_posix(),
                        "迁移文件缺少 revision 定义",
                    )
                )
                continue
            revisions.add(rev)
            if isinstance(down, str):
                referenced_downs.add(down)
            elif isinstance(down, (tuple, list)):
                referenced_downs.update(str(item) for item in down)
        if revisions:
            heads = sorted(revisions - referenced_downs)
            if len(heads) != 1:
                findings.append(
                    ContractFinding(
                        "alembic_multiple_heads",
                        "backend/alembic/versions",
                        f"期望单一迁移 head，实际发现 {len(heads)} 个: {', '.join(heads)}",
                    )
                )

    return findings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="校验前后端跨栈错误码与 Alembic 单头契约。")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="仓库根目录")
    args = parser.parse_args(argv)
    findings = check_contracts(args.root.resolve())
    if not findings:
        sys.stdout.write("cross_stack_contracts: PASS (0 findings)\n")
        return 0
    sys.stdout.write(f"cross_stack_contracts: FAIL ({len(findings)} findings)\n")
    for item in findings:
        sys.stdout.write(f"{item.rule}\t{item.path}\t{item.detail}\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
