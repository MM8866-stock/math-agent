"""模块职责：项目开发、运行与验收脚本（scripts/runtime_env.py）。"""

from __future__ import annotations

import argparse
import base64
from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
import shlex
import sys
import tempfile
from urllib.parse import quote, urlsplit, urlunsplit


_ENV_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RUNTIME_KEYS = (
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "DATABASE_URL_ASYNC",
    "DATABASE_URL_SYNC",
    "REDIS_URL",
    "MINERU_TOKEN",
    "SILICONFLOW_API_KEY",
    "MODEL_SECRET_ENCRYPTION_KEY",
)
_SOURCE_KEYS = ("MINERU_TOKEN", "SILICONFLOW_API_KEY")
_NATIVE_KEYS = (
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_DB",
    "DATABASE_URL_ASYNC",
    "DATABASE_URL_SYNC",
    "REDIS_URL",
    "AUTH_BYPASS_FOR_TEST",
    "MINERU_TOKEN",
    "SILICONFLOW_API_KEY",
    "LLM_ANALYZER_API_KEY",
    "MODEL_SECRET_ENCRYPTION_KEY",
)


@dataclass(frozen=True)
class RuntimeEnvResult:
    """运行时环境初始化的结果：文件路径、是否新建与被补齐的键名。"""
    runtime_path: Path
    created: bool
    initialized_keys: tuple[str, ...]


def _parse_env_value(raw_value: str) -> str:
    value = _strip_unquoted_comment(raw_value)
    lexer = shlex.shlex(value, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    return " ".join(lexer)


def _strip_unquoted_comment(raw_value: str) -> str:
    """Apply dotenv comment rules while preserving ``#`` inside bare values."""

    quote_character: str | None = None
    escaped = False
    for index, character in enumerate(raw_value):
        if escaped:
            escaped = False
            continue
        if character == "\\" and quote_character != "'":
            escaped = True
            continue
        if quote_character is not None:
            if character == quote_character:
                quote_character = None
            continue
        if character in {"'", '"'}:
            quote_character = character
            continue
        comment_boundary = (
            index > 0
            and raw_value[index - 1].isspace()
            and not _character_is_escaped(raw_value, index - 1)
        )
        if character == "#" and comment_boundary:
            return raw_value[:index].rstrip()
    return raw_value


def _character_is_escaped(value: str, index: int) -> bool:
    backslashes = 0
    cursor = index - 1
    while cursor >= 0 and value[cursor] == "\\":
        backslashes += 1
        cursor -= 1
    return backslashes % 2 == 1


def _read_env_file(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise FileNotFoundError(path)

    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        if "=" not in line:
            raise ValueError(f"invalid environment entry on line {line_number}")

        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY_PATTERN.fullmatch(key):
            raise ValueError(f"invalid environment key on line {line_number}")
        try:
            values[key] = _parse_env_value(raw_value)
        except ValueError as error:
            raise ValueError(
                f"invalid environment value on line {line_number}"
            ) from error
    return values


def _fernet_key() -> str:
    return base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")


def _database_url(
    driver: str,
    *,
    user: str,
    password: str,
    database: str,
) -> str:
    encoded_user = quote(user, safe="")
    encoded_password = quote(password, safe="")
    encoded_database = quote(database, safe="")
    return (
        f"postgresql+{driver}://{encoded_user}:{encoded_password}"
        f"@db:5432/{encoded_database}"
    )


def _native_database_url(
    driver: str,
    *,
    user: str,
    password: str,
    database: str,
) -> str:
    encoded_user = quote(user, safe="")
    encoded_password = quote(password, safe="")
    encoded_database = quote(database, safe="")
    return (
        f"postgresql+{driver}://{encoded_user}:{encoded_password}"
        f"@127.0.0.1:5432/{encoded_database}"
    )


def _normalize_loopback_url(value: str, *, schemes: tuple[str, ...]) -> str:
    """把容器服务名转换为本机回环地址，不改变凭据或查询参数。"""

    try:
        parsed = urlsplit(value)
        if parsed.scheme not in schemes or parsed.hostname not in {
            "db",
            "redis",
            "localhost",
        }:
            return value
        host = "127.0.0.1"
        if parsed.port is not None:
            host = f"{host}:{parsed.port}"
        userinfo = ""
        if "@" in parsed.netloc:
            userinfo = parsed.netloc.rsplit("@", 1)[0] + "@"
        return urlunsplit(
            (
                parsed.scheme,
                f"{userinfo}{host}",
                parsed.path,
                parsed.query,
                parsed.fragment,
            )
        )
    except ValueError:
        return value


def _missing_runtime_values(
    runtime_values: Mapping[str, str],
    source_values: Mapping[str, str],
) -> dict[str, str]:
    working_values = dict(runtime_values)
    missing: dict[str, str] = {}

    def add_if_missing(key: str, value: str) -> None:
        existing = working_values.get(key)
        if existing is None or (not existing.strip() and bool(value.strip())):
            working_values[key] = value
            missing[key] = value

    add_if_missing("POSTGRES_USER", "postgres")
    add_if_missing("POSTGRES_PASSWORD", secrets.token_urlsafe(32))
    add_if_missing("POSTGRES_DB", "questionbank")
    add_if_missing(
        "DATABASE_URL_ASYNC",
        _database_url(
            "asyncpg",
            user=working_values["POSTGRES_USER"],
            password=working_values["POSTGRES_PASSWORD"],
            database=working_values["POSTGRES_DB"],
        ),
    )
    add_if_missing(
        "DATABASE_URL_SYNC",
        _database_url(
            "psycopg2",
            user=working_values["POSTGRES_USER"],
            password=working_values["POSTGRES_PASSWORD"],
            database=working_values["POSTGRES_DB"],
        ),
    )
    add_if_missing("REDIS_URL", "redis://redis:6379/0")
    add_if_missing("MINERU_TOKEN", source_values.get("MINERU_TOKEN", ""))
    add_if_missing(
        "SILICONFLOW_API_KEY",
        source_values.get("SILICONFLOW_API_KEY", "")
        or source_values.get("LLM_ANALYZER_API_KEY", ""),
    )
    add_if_missing("MODEL_SECRET_ENCRYPTION_KEY", _fernet_key())
    return missing


def _serialize_env(values: Mapping[str, str]) -> str:
    ordered_keys = [key for key in _RUNTIME_KEYS if key in values]
    ordered_keys.extend(key for key in values if key not in _RUNTIME_KEYS)
    return "".join(f"{key}={shlex.quote(values[key])}\n" for key in ordered_keys)


def _atomic_write(path: Path, content: str) -> None:
    descriptor = -1
    temporary_path: Path | None = None
    try:
        descriptor, temporary_name = tempfile.mkstemp(
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
        )
        temporary_path = Path(temporary_name)
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            descriptor = -1
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, path)
        temporary_path = None
        path.chmod(0o600)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def initialize_runtime_env(
    runtime_path: Path,
    source_path: Path | None,
) -> RuntimeEnvResult:
    """确保 runtime.env 存在且关键键有值：缺失时原子补写并收紧到 0600，返回初始化结果。"""
    runtime_path = Path(runtime_path)
    source_path = None if source_path is None else Path(source_path)
    created = not runtime_path.exists()
    runtime_values = {} if created else _read_env_file(runtime_path)
    source_values: dict[str, str] = {}
    if source_path is not None and (
        created or any(not runtime_values.get(key, "").strip() for key in _SOURCE_KEYS)
    ):
        source_values = _read_env_file(source_path)
    missing_values = _missing_runtime_values(runtime_values, source_values)

    if missing_values:
        runtime_values.update(missing_values)
        _atomic_write(runtime_path, _serialize_env(runtime_values))
    else:
        runtime_path.chmod(0o600)

    return RuntimeEnvResult(
        runtime_path=runtime_path,
        created=created,
        initialized_keys=tuple(missing_values),
    )


def initialize_native_env(
    target_path: Path,
    runtime_source_path: Path | None = None,
) -> RuntimeEnvResult:
    """生成 Mac 原生应用共用的 ``backend/.env``。

    只补齐缺失键；已有目标值和未识别键保留。集成 Compose 的服务名只在
    数据库/Redis URL 中转换为回环地址，批准的秘密按原名保存，并额外提供
    分析器兼容映射。写入沿用 0600 原子替换，不在返回值或日志中携带值。
    """

    target_path = Path(target_path)
    runtime_source_path = (
        None if runtime_source_path is None else Path(runtime_source_path)
    )
    created = not target_path.exists()
    target_values = {} if created else _read_env_file(target_path)

    source_values: dict[str, str] = {}
    source_needed = created or any(
        not target_values.get(key, "").strip()
        for key in (
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_DB",
            "MINERU_TOKEN",
            "SILICONFLOW_API_KEY",
            "MODEL_SECRET_ENCRYPTION_KEY",
        )
    )
    if (
        runtime_source_path is not None
        and source_needed
        and not runtime_source_path.is_file()
    ):
        raise FileNotFoundError(runtime_source_path)
    if runtime_source_path is not None and source_needed:
        source_values = _read_env_file(runtime_source_path)

    working_values = dict(target_values)
    changed_keys: list[str] = []

    def add_if_missing(key: str, value: str) -> None:
        existing = working_values.get(key)
        if existing is None or (not existing.strip() and bool(value.strip())):
            working_values[key] = value
            changed_keys.append(key)

    add_if_missing("POSTGRES_USER", source_values.get("POSTGRES_USER", "") or "postgres")
    add_if_missing(
        "POSTGRES_PASSWORD",
        source_values.get("POSTGRES_PASSWORD", "") or secrets.token_urlsafe(32),
    )
    add_if_missing("POSTGRES_DB", source_values.get("POSTGRES_DB", "") or "questionbank")
    add_if_missing(
        "DATABASE_URL_ASYNC",
        _native_database_url(
            "asyncpg",
            user=working_values["POSTGRES_USER"],
            password=working_values["POSTGRES_PASSWORD"],
            database=working_values["POSTGRES_DB"],
        ),
    )
    add_if_missing(
        "DATABASE_URL_SYNC",
        _native_database_url(
            "psycopg2",
            user=working_values["POSTGRES_USER"],
            password=working_values["POSTGRES_PASSWORD"],
            database=working_values["POSTGRES_DB"],
        ),
    )
    add_if_missing(
        "REDIS_URL",
        source_values.get("REDIS_URL", "") or "redis://127.0.0.1:6379/0",
    )
    add_if_missing("AUTH_BYPASS_FOR_TEST", "1")
    add_if_missing("MINERU_TOKEN", source_values.get("MINERU_TOKEN", ""))

    source_siliconflow_key = source_values.get(
        "SILICONFLOW_API_KEY",
        "",
    ) or source_values.get("LLM_ANALYZER_API_KEY", "")
    add_if_missing("SILICONFLOW_API_KEY", source_siliconflow_key)
    add_if_missing("LLM_ANALYZER_API_KEY", working_values.get("SILICONFLOW_API_KEY", ""))
    add_if_missing(
        "MODEL_SECRET_ENCRYPTION_KEY",
        source_values.get("MODEL_SECRET_ENCRYPTION_KEY", "") or _fernet_key(),
    )

    normalized_async = _normalize_loopback_url(
        working_values["DATABASE_URL_ASYNC"],
        schemes=("postgresql+asyncpg",),
    )
    if normalized_async != working_values["DATABASE_URL_ASYNC"]:
        working_values["DATABASE_URL_ASYNC"] = normalized_async
        changed_keys.append("DATABASE_URL_ASYNC")
    normalized_sync = _normalize_loopback_url(
        working_values["DATABASE_URL_SYNC"],
        schemes=("postgresql+psycopg2",),
    )
    if normalized_sync != working_values["DATABASE_URL_SYNC"]:
        working_values["DATABASE_URL_SYNC"] = normalized_sync
        changed_keys.append("DATABASE_URL_SYNC")
    normalized_redis = _normalize_loopback_url(
        working_values["REDIS_URL"],
        schemes=("redis", "rediss"),
    )
    if normalized_redis != working_values["REDIS_URL"]:
        working_values["REDIS_URL"] = normalized_redis
        changed_keys.append("REDIS_URL")

    unique_changed_keys = tuple(dict.fromkeys(changed_keys))
    if unique_changed_keys:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(
            target_path,
            _serialize_native_env(working_values),
        )
    elif target_path.exists():
        target_path.chmod(0o600)

    return RuntimeEnvResult(
        runtime_path=target_path,
        created=created,
        initialized_keys=unique_changed_keys,
    )


def _serialize_native_env(values: Mapping[str, str]) -> str:
    ordered_keys = [key for key in _NATIVE_KEYS if key in values]
    ordered_keys.extend(key for key in values if key not in _NATIVE_KEYS)
    return "".join(f"{key}={shlex.quote(values[key])}\n" for key in ordered_keys)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Initialize the runtime env file")
    subparsers = parser.add_subparsers(dest="command", required=True)
    init_parser = subparsers.add_parser("init", help="create or complete runtime env")
    init_parser.add_argument("--runtime", type=Path, required=True)
    init_parser.add_argument("--source", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    """解析参数初始化运行时环境文件，失败只打印提示并返回 1。"""
    arguments = _build_parser().parse_args(argv)
    try:
        result = initialize_runtime_env(arguments.runtime, arguments.source)
    except Exception:
        print("Runtime configuration initialization failed.", file=sys.stderr)
        return 1

    if result.initialized_keys:
        print(
            "Initialized runtime configuration keys: "
            + ", ".join(result.initialized_keys)
        )
    else:
        print("Runtime configuration is already initialized.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
