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
from urllib.parse import quote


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


@dataclass(frozen=True)
class RuntimeEnvResult:
    runtime_path: Path
    created: bool
    initialized_keys: tuple[str, ...]


def _parse_env_value(raw_value: str) -> str:
    lexer = shlex.shlex(raw_value, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    return " ".join(lexer)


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


def _missing_runtime_values(
    runtime_values: Mapping[str, str],
    source_values: Mapping[str, str],
) -> dict[str, str]:
    working_values = dict(runtime_values)
    missing: dict[str, str] = {}

    def add_if_missing(key: str, value: str) -> None:
        if key not in working_values:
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
        source_values.get("LLM_ANALYZER_API_KEY", ""),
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
    runtime_path = Path(runtime_path)
    source_path = None if source_path is None else Path(source_path)
    created = not runtime_path.exists()
    runtime_values = {} if created else _read_env_file(runtime_path)
    source_values: dict[str, str] = {}
    if source_path is not None and (
        created or any(key not in runtime_values for key in _SOURCE_KEYS)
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


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Initialize the runtime env file")
    subparsers = parser.add_subparsers(dest="command", required=True)
    init_parser = subparsers.add_parser("init", help="create or complete runtime env")
    init_parser.add_argument("--runtime", type=Path, required=True)
    init_parser.add_argument("--source", type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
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
