#!/usr/bin/env python3
"""Mac 原生开发环境的显式配置、doctor 和依赖 bootstrap。"""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import hashlib
import math
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import uuid
from urllib.parse import unquote, urlsplit

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.runtime_env import _read_env_file, initialize_native_env
from scripts.runtime_storage import StorageMigrationError, check_local_export_status


CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
_PLAYWRIGHT_VERSION = "1.60.0"
_PLAYWRIGHT_CHROMIUM_REVISION = "1223"

# 版本口径：以下是最低要求，只有低于它才 FAIL；推荐基线仅用于提示，不参与判定。
# CI、.python-version 与 .nvmrc 继续钉推荐基线，本机不要求与之一致。
_MINIMUM_PYTHON = (3, 12)
_RECOMMENDED_PYTHON = "3.14"
# Node 下界由本项目自定，不再沿用 Next.js 的 >=20.9.0：实测 Node 23.9.0 下
# @mswjs/interceptors 的 finalizeResponse 抛 TypeError，前端 638 个用例里 69 个失败；
# Node 24.18.0（CI 与 .nvmrc 的基线）全过。
_MINIMUM_NODE = (24,)
_RECOMMENDED_NODE = "24"
_MINIMUM_NPM = (10,)
_RECOMMENDED_NPM = "11"
_PYTHON_VERSION_PATTERN = r"Python (\d+(?:\.\d+)*)"
_NODE_VERSION_PATTERN = r"v(\d+(?:\.\d+)*)"
_NPM_VERSION_PATTERN = r"(\d+(?:\.\d+)*)$"


def _format_version(parts: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in parts)


def _version_label(tool: str, minimum: tuple[int, ...], recommended: str) -> str:
    floor = _format_version(minimum)
    if recommended == floor:
        return f"{tool} >={floor}"
    return f"{tool} >={floor}（推荐 {recommended}）"


def _parse_version(text: str, pattern: str) -> tuple[int, ...] | None:
    """从命令输出里取第一行匹配到的版本号；匹配不到返回 None。"""
    for line in text.splitlines():
        matched = re.match(pattern, line.strip())
        if matched:
            return tuple(int(part) for part in matched.group(1).split("."))
    return None


def _version_at_least(
    result: subprocess.CompletedProcess[str],
    pattern: str,
    minimum: tuple[int, ...],
) -> bool:
    """命令成功且能解析出版本号，并且不低于最低要求。"""
    if result.returncode != 0:
        return False
    parsed = _parse_version(_combined_output(result), pattern)
    if parsed is None:
        return False
    padded = parsed + (0,) * (len(minimum) - len(parsed))
    return padded >= minimum


def _python_platform_at_least(
    result: subprocess.CompletedProcess[str],
    expected_os: str,
    expected_arch: str,
) -> bool:
    """校验 venv 自报的 Python 主次版本、系统和架构。"""
    if result.returncode != 0:
        return False
    for line in _combined_output(result).splitlines():
        fields = line.strip().split("|")
        if len(fields) != 3:
            continue
        try:
            version = tuple(int(part) for part in fields[0].split("."))
        except ValueError:
            continue
        return version >= _MINIMUM_PYTHON and fields[1:] == [expected_os, expected_arch]
    return False


def _python_executable(env: Mapping[str, str]) -> str:
    return env.get("MATH_AGENT_PYTHON") or sys.executable

_NODE_LOCK_MARKER = ".math-agent-lock-sha256"
_DEFAULT_COMMAND_TIMEOUT_SECONDS = 120.0
_DEPENDENCY_INSTALL_TIMEOUT_SECONDS = 1800.0
_PROCESS_TERMINATE_GRACE_SECONDS = 0.2
_BOOTSTRAP_LOCK_NAME = "native-bootstrap.lock"
_STORAGE_CONFLICT_ERRORS = (
    "storage_directory_missing",
    "storage_export_marker_invalid",
    "storage_reserved_marker_rejected",
    "storage_source_changed",
    "storage_symlink_rejected",
    "storage_target_conflict",
    "storage_unsupported_entry",
)
_NATIVE_ENV_KEYS = (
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


class BootstrapError(RuntimeError):
    """依赖 bootstrap 失败，且不暴露子进程的原始输出。"""


@dataclass(frozen=True)
class DoctorCheck:
    """一条体检项：标签与是否通过。"""
    label: str
    ok: bool


@dataclass(frozen=True)
class DoctorReport:
    """体检结果集合；ok 表示所有检查项都通过。"""
    checks: tuple[DoctorCheck, ...]

    @property
    def ok(self) -> bool:
        """所有检查项都通过时返回 True。"""
        return all(check.ok for check in self.checks)


@dataclass(frozen=True)
class BootstrapResult:
    """依赖 bootstrap 的结果：Python 解释器与两个 node_modules 路径。"""
    python_path: Path
    frontend_node_modules: Path
    zjw_node_modules: Path


def _command_timeout_seconds(
    command: Sequence[str],
    env: Mapping[str, str] | None,
) -> float:
    parts = tuple(str(part) for part in command)
    dependency_install = (
        (parts and Path(parts[0]).name == "npm" and "ci" in parts)
        or ("pip" in parts and "install" in parts)
    )
    default = (
        _DEPENDENCY_INSTALL_TIMEOUT_SECONDS
        if dependency_install
        else _DEFAULT_COMMAND_TIMEOUT_SECONDS
    )
    raw_value = (env or {}).get("MATH_AGENT_COMMAND_TIMEOUT_SECONDS")
    if raw_value is None:
        return default
    try:
        configured = float(raw_value)
    except ValueError:
        return default
    return configured if math.isfinite(configured) and configured > 0 else default


def _default_runner(
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command_list = list(command)
    process = subprocess.Popen(
        command_list,
        cwd=None if cwd is None else str(cwd),
        env=None if env is None else dict(env),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    timeout = _command_timeout_seconds(command, env)
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as error:
        _terminate_process_group(process)
        raise subprocess.TimeoutExpired(
            command_list,
            timeout,
            output=error.output,
            stderr=error.stderr,
        ) from error
    return subprocess.CompletedProcess(command_list, process.returncode, stdout, stderr)


def _terminate_process_group(process: subprocess.Popen[str]) -> None:
    """Terminate and reap the complete session created by ``_default_runner``."""

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        process.communicate()
        return
    except PermissionError:
        pass

    # Keep the group leader unreaped while descendants handle SIGTERM. This
    # reserves the PGID until the final group-wide SIGKILL has been sent.
    deadline = time.monotonic() + _PROCESS_TERMINATE_GRACE_SECONDS
    while time.monotonic() < deadline:
        time.sleep(min(0.02, max(0.0, deadline - time.monotonic())))
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        process.communicate()
    except (ProcessLookupError, PermissionError):
        pass


def _effective_env(environ: Mapping[str, str] | None) -> dict[str, str]:
    values = dict(os.environ)
    if environ is not None:
        values.update(environ)
    return values


def _invoke(
    runner: CommandRunner,
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return runner(list(command), cwd=cwd, env=None if env is None else dict(env))
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(list(command), 1, "", "")


def _combined_output(result: subprocess.CompletedProcess[str]) -> str:
    return f"{result.stdout or ''}\n{result.stderr or ''}"


def _command_ok(
    runner: CommandRunner,
    command: Sequence[str],
    *,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> bool:
    return _invoke(runner, command, cwd=cwd, env=env).returncode == 0


def _root_paths(root: Path) -> tuple[Path, Path, Path, Path]:
    root = Path(root).resolve()
    return root, root / "backend", root / "frontend", root / "scripts" / "zjw"


def _lock_hash(backend: Path) -> str:
    return hashlib.sha256((backend / "requirements-dev.txt").read_bytes()).hexdigest()


def _node_lock_hash(project: Path) -> str:
    return hashlib.sha256((project / "package-lock.json").read_bytes()).hexdigest()


def _playwright_cache_ready(env: Mapping[str, str]) -> bool:
    home = Path(env.get("HOME", str(Path.home())))
    cache_root = Path(
        env.get(
            "PLAYWRIGHT_BROWSERS_PATH",
            str(home / "Library" / "Caches" / "ms-playwright"),
        )
    )
    headless_root = cache_root / f"chromium_headless_shell-{_PLAYWRIGHT_CHROMIUM_REVISION}"
    if not headless_root.is_dir():
        return False
    return any(
        path.is_file() and os.access(path, os.X_OK)
        for path in headless_root.rglob("chrome-headless-shell")
    )


def _env_file_status(backend: Path) -> bool:
    env_file = backend / ".env"
    if not env_file.is_file() or stat.S_IMODE(env_file.stat().st_mode) != 0o600:
        return False
    try:
        values = _read_env_file(env_file)
    except (OSError, ValueError):
        return False
    if any(key not in values for key in _NATIVE_ENV_KEYS):
        return False
    database_schemes = {
        "DATABASE_URL_ASYNC": "postgresql+asyncpg",
        "DATABASE_URL_SYNC": "postgresql+psycopg2",
    }
    for key, expected_scheme in database_schemes.items():
        try:
            parsed = urlsplit(values[key])
            if (
                parsed.scheme != expected_scheme
                or parsed.hostname != "127.0.0.1"
                or parsed.port != 5432
                or unquote(parsed.username or "") != values["POSTGRES_USER"]
                or unquote(parsed.password or "") != values["POSTGRES_PASSWORD"]
                or unquote(parsed.path.lstrip("/")) != values["POSTGRES_DB"]
            ):
                return False
        except (UnicodeError, ValueError):
            return False
    try:
        redis_url = urlsplit(values["REDIS_URL"])
        if (
            redis_url.scheme != "redis"
            or redis_url.hostname != "127.0.0.1"
            or redis_url.port != 6379
        ):
            return False
    except (UnicodeError, ValueError):
        return False
    if values["AUTH_BYPASS_FOR_TEST"] not in {"0", "1"}:
        return False
    return True


def _host_tool_checks(
    runner: CommandRunner,
    env: Mapping[str, str],
) -> list[DoctorCheck]:
    python_exe = _python_executable(env)
    node_exe = env.get("MATH_AGENT_NODE", "node")
    npm_exe = env.get("MATH_AGENT_NPM", "npm")
    checks: list[DoctorCheck] = []

    python_version = _invoke(runner, [python_exe, "--version"], env=env)
    checks.append(
        DoctorCheck(
            _version_label("Python", _MINIMUM_PYTHON, _RECOMMENDED_PYTHON),
            _version_at_least(python_version, _PYTHON_VERSION_PATTERN, _MINIMUM_PYTHON),
        )
    )
    node_version = _invoke(runner, [node_exe, "--version"], env=env)
    checks.append(
        DoctorCheck(
            _version_label("Node", _MINIMUM_NODE, _RECOMMENDED_NODE),
            _version_at_least(node_version, _NODE_VERSION_PATTERN, _MINIMUM_NODE),
        )
    )
    npm_version = _invoke(runner, [npm_exe, "--version"], env=env)
    checks.append(
        DoctorCheck(
            _version_label("npm", _MINIMUM_NPM, _RECOMMENDED_NPM),
            _version_at_least(npm_version, _NPM_VERSION_PATTERN, _MINIMUM_NPM),
        )
    )
    checks.extend(
        (
            DoctorCheck("Docker CLI", _command_ok(runner, ["docker", "version"], env=env)),
            DoctorCheck(
                "Docker Compose",
                _command_ok(runner, ["docker", "compose", "version"], env=env),
            ),
            DoctorCheck("Docker Engine", _command_ok(runner, ["docker", "info"], env=env)),
        )
    )
    libmagic = _invoke(
        runner,
        [
            python_exe,
            "-c",
            "import ctypes, ctypes.util; name=ctypes.util.find_library('magic'); "
            "assert name; ctypes.CDLL(name)",
        ],
        env=env,
    )
    checks.append(DoctorCheck("libmagic", libmagic.returncode == 0))
    return checks


def _venv_checks(
    backend: Path,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> list[DoctorCheck]:
    active = backend / ".venv"
    stable: Path | None = None
    if (backend / "requirements-dev.txt").is_file():
        try:
            stable = backend / ".venvs" / _lock_hash(backend)
        except OSError:
            stable = None
    valid_link = False
    if stable is not None and active.is_symlink():
        try:
            valid_link = active.resolve() == stable.resolve()
        except OSError:
            valid_link = False
    checks = [DoctorCheck("Python dependencies", valid_link)]
    if not valid_link or stable is None:
        checks.append(DoctorCheck("Python dependency runtime", False))
        return checks
    python_path = stable / "bin" / "python"
    version = _invoke(runner, [str(python_path), "--version"], env=env)
    platform_result = _invoke(
        runner,
        [str(python_path), "-c", "import platform,sys; print(f'{sys.version_info.major}.{sys.version_info.minor}|{platform.system()}|{platform.machine()}')"],
        env=env,
    )
    pip_check = _invoke(runner, [str(python_path), "-m", "pip", "check"], env=env)
    celery = _invoke(runner, [str(stable / "bin" / "celery"), "--version"], env=env)
    expected_os = env.get("MATH_AGENT_EXPECTED_OS", "Darwin")
    expected_arch = env.get("MATH_AGENT_EXPECTED_ARCH", "arm64")
    platform_ok = _python_platform_at_least(platform_result, expected_os, expected_arch)
    checks.append(
        DoctorCheck(
            "Python dependency runtime",
            _version_at_least(version, _PYTHON_VERSION_PATTERN, _MINIMUM_PYTHON)
            and platform_ok
            and pip_check.returncode == 0
            and celery.returncode == 0,
        )
    )
    return checks


def _node_project_checks(
    project: Path,
    label: str,
    node_exe: str,
    npm_exe: str,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> list[DoctorCheck]:
    modules = project / "node_modules"
    installed = modules.is_dir()
    npm_ls = _invoke(
        runner,
        [npm_exe, "ls", "--depth=0", "--json", "--ignore-scripts"],
        cwd=project,
        env=env,
    )
    marker = modules / _NODE_LOCK_MARKER
    lock_matches = False
    if (project / "package-lock.json").is_file():
        try:
            lock_matches = (
                marker.is_file()
                and marker.read_text(encoding="utf-8").strip()
                == _node_lock_hash(project)
            )
        except (OSError, UnicodeError):
            lock_matches = False
    checks = [
        DoctorCheck(
            f"{label} dependencies",
            installed and lock_matches and npm_ls.returncode == 0,
        )
    ]
    playwright = _invoke(
        runner,
        [str(modules / ".bin" / "playwright"), "--version"],
        cwd=project,
        env=env,
    )
    checks.append(
        DoctorCheck(
            f"{label} Playwright {_PLAYWRIGHT_VERSION}",
            installed
            and playwright.returncode == 0
            and f"Version {_PLAYWRIGHT_VERSION}" in _combined_output(playwright),
        )
    )
    if label == "frontend":
        swc = _invoke(
            runner,
            [node_exe, "-e", "require('next/package.json'); require('@next/swc-darwin-arm64')"],
            cwd=project,
            env=env,
        )
        checks.append(DoctorCheck("Next Darwin/arm64 SWC", swc.returncode == 0))
    return checks


def _service_checks(
    runner: CommandRunner,
    env: Mapping[str, str],
    python_exe: str,
    backend: Path,
    zjw: Path,
) -> list[DoctorCheck]:
    ports = _invoke(
        runner,
        [
            python_exe,
            "-c",
            "import socket; "
            "[socket.create_connection(('127.0.0.1', port), 2).close() for port in (5432,6379)]",
        ],
        env=env,
    )
    docker_ports = _invoke(
        runner,
        ["docker", "ps", "--format", "{{.Ports}}"],
        env=env,
    )
    port_output = _combined_output(docker_ports)
    loopback_ports = (
        "127.0.0.1:5432->" in port_output and "127.0.0.1:6379->" in port_output
    )
    checks = [DoctorCheck("PostgreSQL/Redis loopback ports", ports.returncode == 0 and loopback_ports)]
    credentials_ok = False
    try:
        native_values = _read_env_file(backend / ".env")
        credential_env = dict(env)
        credential_env.update(
            {
                "DATABASE_URL_ASYNC": native_values["DATABASE_URL_ASYNC"],
                "DATABASE_URL_SYNC": native_values["DATABASE_URL_SYNC"],
                "REDIS_URL": native_values["REDIS_URL"],
            }
        )
        dependency_python = backend / ".venv" / "bin" / "python"
        credentials = _invoke(
            runner,
            [
                str(dependency_python),
                "-c",
                "import asyncio, os, asyncpg, psycopg2, redis\n"
                "async def check_async():\n"
                "    url = os.environ['DATABASE_URL_ASYNC'].replace('postgresql+asyncpg://', 'postgresql://', 1)\n"
                "    connection = await asyncpg.connect(url, timeout=3)\n"
                "    assert await connection.fetchval('SELECT 1') == 1\n"
                "    await connection.close()\n"
                "asyncio.run(check_async())\n"
                "sync_url = os.environ['DATABASE_URL_SYNC'].replace('postgresql+psycopg2://', 'postgresql://', 1)\n"
                "connection = psycopg2.connect(sync_url, connect_timeout=3)\n"
                "cursor = connection.cursor()\n"
                "cursor.execute('SELECT 1')\n"
                "assert cursor.fetchone() == (1,)\n"
                "cursor.close()\n"
                "connection.close()\n"
                "assert redis.from_url(os.environ['REDIS_URL'], socket_connect_timeout=3).ping()\n",
            ],
            env=credential_env,
        )
        credentials_ok = credentials.returncode == 0
    except (KeyError, OSError, ValueError):
        credentials_ok = False
    checks.append(DoctorCheck("PostgreSQL/Redis credentials", credentials_ok))
    storage_volume = env.get("MATH_AGENT_STORAGE_VOLUME", "math-agent-storage-data")
    docker_cli = _invoke(runner, ["docker", "version"], env=env)
    docker_engine = _invoke(runner, ["docker", "info"], env=env)
    tooling_available = docker_cli.returncode == 0 and docker_engine.returncode == 0
    volume = tooling_available and _command_ok(
        runner,
        ["docker", "volume", "inspect", storage_volume],
        env=env,
    )
    storage = zjw.parent.parent / "backend" / "storage"
    try:
        if not tooling_available:
            storage_state = "tooling-unavailable"
        else:
            local_state = check_local_export_status(
                storage,
                source_available=volume,
            ).action
            storage_state = local_state
        if tooling_available and volume:
            runtime_tools_image = env.get(
                "MATH_AGENT_RUNTIME_TOOLS_IMAGE",
                "math-agent-runtime-tools:local",
            )
            live_check = _invoke(
                runner,
                [
                    "docker",
                    "run",
                    "--rm",
                    "--mount",
                    f"type=volume,source={storage_volume},target=/source,readonly",
                    "--mount",
                    f"type=bind,source={storage},target=/target,readonly",
                    "--entrypoint",
                    "python",
                    runtime_tools_image,
                    "/opt/math-agent/runtime_storage.py",
                    "check-export",
                    "--source",
                    "/source",
                    "--target",
                    "/target",
                ],
                env=env,
            )
            storage_state = "tooling-unavailable"
            if live_check.returncode == 0:
                first_line = next(
                    (
                        line.strip()
                        for line in (live_check.stdout or "").splitlines()
                        if line.strip()
                    ),
                    "",
                )
                if first_line.startswith("action="):
                    candidate = first_line.partition(" ")[0].removeprefix("action=")
                    if candidate in {"no_data", "export_required", "ready"}:
                        storage_state = candidate
            elif any(
                reason in _combined_output(live_check)
                for reason in _STORAGE_CONFLICT_ERRORS
            ):
                storage_state = "conflict"
    except (OSError, StorageMigrationError):
        storage_state = "conflict"
    checks.append(
        DoctorCheck(
            f"storage status: {storage_state}",
            storage_state in {"no_data", "ready"},
        )
    )
    checks.append(_model_readiness_check(runner, env, backend))
    return checks


def _model_readiness_check(
    runner: CommandRunner,
    env: Mapping[str, str],
    backend: Path,
) -> DoctorCheck:
    """只调用脱敏的 model-status，把四态映射为一个就绪类别；不做网络探测或写入。

    bootstrap-required / rebuild-required 属于正常待处理状态，不阻塞无关页面启动；
    只有 configuration-error 或命令本身失败才算未就绪。
    """

    dependency_python = backend / ".venv" / "bin" / "python"
    result = _invoke(
        runner,
        [str(dependency_python), "-m", "app.cli", "model-status"],
        cwd=backend,
        env=env,
    )
    status = "configuration-error"
    if result.returncode == 0:
        valid_statuses = {
            "active",
            "bootstrap-required",
            "rebuild-required",
            "configuration-error",
        }
        reported = [
            line.strip()
            for line in (result.stdout or "").splitlines()
            if line.strip() in valid_statuses
        ]
        if reported:
            status = reported[-1]
    return DoctorCheck(
        f"model readiness: {status}",
        status != "configuration-error",
    )


def run_doctor(
    root: Path,
    *,
    runner: CommandRunner | None = None,
    environ: Mapping[str, str] | None = None,
) -> DoctorReport:
    """只读聚合所有环境检查；不因首个失败提前返回。"""

    root, backend, frontend, zjw = _root_paths(Path(root))
    del root
    command_runner = _default_runner if runner is None else runner
    env = _effective_env(environ)
    checks = _host_tool_checks(command_runner, env)
    checks.append(
        DoctorCheck(
            f"Playwright Chromium revision {_PLAYWRIGHT_CHROMIUM_REVISION}",
            _playwright_cache_ready(env),
        )
    )
    checks.append(DoctorCheck("backend/.env", _env_file_status(backend)))
    checks.extend(_venv_checks(backend, command_runner, env))
    node_exe = env.get("MATH_AGENT_NODE", "node")
    npm_exe = env.get("MATH_AGENT_NPM", "npm")
    checks.extend(_node_project_checks(frontend, "frontend", node_exe, npm_exe, command_runner, env))
    checks.extend(_node_project_checks(zjw, "ZJW", node_exe, npm_exe, command_runner, env))
    browser = _invoke(
        command_runner,
        [
            node_exe,
            "--input-type=module",
            "-e",
            "import { chromium } from 'playwright'; const b=await chromium.launch({headless:true}); await b.close();",
        ],
        cwd=zjw,
        env=env,
    )
    checks.append(DoctorCheck("Playwright Chromium cache", browser.returncode == 0))
    checks.extend(
        _service_checks(
            command_runner,
            env,
            _python_executable(env),
            backend,
            zjw,
        )
    )
    return DoctorReport(tuple(checks))


def _assert_shared_preflight(
    root: Path,
    backend: Path,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> None:
    checks = _host_tool_checks(runner, env)
    checks.append(
        DoctorCheck(
            f"Playwright Chromium revision {_PLAYWRIGHT_CHROMIUM_REVISION}",
            _playwright_cache_ready(env),
        )
    )
    checks.append(DoctorCheck("backend/.env", _env_file_status(backend)))
    if not all(check.ok for check in checks):
        raise BootstrapError("shared prerequisites are not ready")


def _venv_smoke(
    stable: Path,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> bool:
    python_path = stable / "bin" / "python"
    if not python_path.is_file():
        return False
    version = _invoke(runner, [str(python_path), "--version"], env=env)
    platform_result = _invoke(
        runner,
        [str(python_path), "-c", "import platform,sys; print(f'{sys.version_info.major}.{sys.version_info.minor}|{platform.system()}|{platform.machine()}')"],
        env=env,
    )
    pip_check = _invoke(runner, [str(python_path), "-m", "pip", "check"], env=env)
    celery = _invoke(runner, [str(stable / "bin" / "celery"), "--version"], env=env)
    expected_os = env.get("MATH_AGENT_EXPECTED_OS", "Darwin")
    expected_arch = env.get("MATH_AGENT_EXPECTED_ARCH", "arm64")
    return (
        _version_at_least(version, _PYTHON_VERSION_PATTERN, _MINIMUM_PYTHON)
        and _python_platform_at_least(platform_result, expected_os, expected_arch)
        and pip_check.returncode == 0
        and celery.returncode == 0
    )


def _prepare_python(
    backend: Path,
    runner: CommandRunner,
    env: Mapping[str, str],
) -> tuple[Path, bool, Path | None]:
    lock = backend / "requirements-dev.txt"
    if not lock.is_file():
        raise BootstrapError("backend development lock is missing")
    stable = backend / ".venvs" / _lock_hash(backend)
    stable.parent.mkdir(parents=True, exist_ok=True)
    created = False
    quarantine: Path | None = None
    if stable.exists():
        if not _venv_smoke(stable, runner, env):
            quarantine = stable.with_name(f".{stable.name}.invalid-{uuid.uuid4().hex}")
            os.replace(stable, quarantine)
            created = True
    if not stable.exists():
        python_exe = _python_executable(env)
        created = True
        if not _command_ok(
            runner,
            [python_exe, "-m", "venv", str(stable)],
            cwd=backend,
            env=env,
        ):
            _remove_path(stable)
            if quarantine is not None and quarantine.exists():
                os.replace(quarantine, stable)
            raise BootstrapError("Python virtual environment creation failed")
        python_path = stable / "bin" / "python"
        pip_index = env.get(
            "MATH_AGENT_PIP_INDEX_URL",
            "https://pypi.tuna.tsinghua.edu.cn/simple",
        )
        if not _command_ok(
            runner,
            [
                str(python_path),
                "-m",
                "pip",
                "install",
                "--index-url",
                pip_index,
                "-r",
                str(lock),
            ],
            cwd=backend,
            env=env,
        ) or not _venv_smoke(stable, runner, env):
            _remove_path(stable)
            if quarantine is not None and quarantine.exists():
                os.replace(quarantine, stable)
            raise BootstrapError("Python virtual environment smoke failed")
    return stable, created, quarantine


def _prepare_node_project(
    project: Path,
    runner: CommandRunner,
    env: Mapping[str, str],
    *,
    browser_smoke: bool,
) -> tuple[Path, Path]:
    for manifest in ("package.json", "package-lock.json"):
        if not (project / manifest).is_file():
            raise BootstrapError(f"Node manifest missing for {project.name}")
    staging = Path(
        tempfile.mkdtemp(prefix=".node_modules.", dir=project)
    )
    try:
        for manifest in ("package.json", "package-lock.json"):
            shutil.copy2(project / manifest, staging / manifest)
        npm_exe = env.get("MATH_AGENT_NPM", "npm")
        npm_registry = env.get(
            "MATH_AGENT_NPM_REGISTRY",
            "https://registry.npmmirror.com",
        )
        if not _command_ok(
            runner,
            [npm_exe, "ci", "--registry", npm_registry],
            cwd=staging,
            env=env,
        ):
            raise BootstrapError(f"Node dependency install failed for {project.name}")
        modules = staging / "node_modules"
        playwright = modules / ".bin" / "playwright"
        version = _invoke(runner, [str(playwright), "--version"], cwd=staging, env=env)
        if version.returncode != 0 or f"Version {_PLAYWRIGHT_VERSION}" not in _combined_output(version):
            raise BootstrapError(f"Playwright version check failed for {project.name}")
        node_exe = env.get("MATH_AGENT_NODE", "node")
        if project.name == "frontend":
            swc = _invoke(
                runner,
                [node_exe, "-e", "require('next/package.json'); require('@next/swc-darwin-arm64')"],
                cwd=staging,
                env=env,
            )
            if swc.returncode != 0:
                raise BootstrapError("Next native SWC smoke failed")
        elif browser_smoke:
            browser = _invoke(
                runner,
                [
                    node_exe,
                    "--input-type=module",
                    "-e",
                    "import { chromium } from 'playwright'; const b=await chromium.launch({headless:true}); await b.close();",
                ],
                cwd=staging,
                env=env,
            )
            if browser.returncode != 0:
                raise BootstrapError("Playwright Chromium smoke failed")
        (modules / _NODE_LOCK_MARKER).write_text(
            _node_lock_hash(project) + "\n",
            encoding="utf-8",
        )
        return staging, modules
    except Exception:
        _remove_path(staging)
        if isinstance(sys.exc_info()[1], BootstrapError):
            raise
        raise BootstrapError(f"Node dependency preparation failed for {project.name}") from None


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink(missing_ok=True)
    elif path.is_dir():
        shutil.rmtree(path, ignore_errors=True)


def _make_venv_link(backend: Path, stable: Path) -> Path:
    link = backend / f".venv.link-{uuid.uuid4().hex}"
    link.symlink_to(Path(".venvs") / stable.name)
    return link


def _atomic_swap(replacements: Sequence[tuple[Path, Path]]) -> None:
    backups: list[tuple[Path, Path]] = []
    placed: list[Path] = []
    try:
        for target, replacement in replacements:
            backup = target.with_name(f".{target.name}.backup-{uuid.uuid4().hex}")
            if target.exists() or target.is_symlink():
                os.replace(target, backup)
                backups.append((target, backup))
            os.replace(replacement, target)
            placed.append(target)
    except Exception:
        for target in reversed(placed):
            _remove_path(target)
        for target, backup in reversed(backups):
            if backup.exists() or backup.is_symlink():
                os.replace(backup, target)
        raise
    for _, backup in backups:
        _remove_path(backup)


@contextmanager
def _bootstrap_lock(root: Path):
    runtime_dir = Path(root) / ".runtime"
    if runtime_dir.is_symlink():
        raise BootstrapError("native bootstrap lock directory is unsafe")
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    runtime_dir.chmod(0o700)
    lock_path = runtime_dir / _BOOTSTRAP_LOCK_NAME
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except OSError as error:
        raise BootstrapError("native bootstrap lock could not be opened") from error
    try:
        os.fchmod(descriptor, 0o600)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise BootstrapError("another native dependency bootstrap is running") from error
        try:
            yield
        finally:
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


def bootstrap_dependencies(
    root: Path,
    *,
    runner: CommandRunner | None = None,
    environ: Mapping[str, str] | None = None,
) -> BootstrapResult:
    """在锁内按需安装后端与前端依赖，返回 bootstrap 结果。"""
    root = Path(root).resolve()
    with _bootstrap_lock(root):
        return _bootstrap_dependencies_locked(
            root,
            runner=runner,
            environ=environ,
        )


def _bootstrap_dependencies_locked(
    root: Path,
    *,
    runner: CommandRunner | None = None,
    environ: Mapping[str, str] | None = None,
) -> BootstrapResult:
    """在所有 smoke 成功后切换 Python、前端和 ZJW 三套生成依赖。"""

    root, backend, frontend, zjw = _root_paths(Path(root))
    command_runner = _default_runner if runner is None else runner
    env = _effective_env(environ)
    _assert_shared_preflight(root, backend, command_runner, env)

    stable: Path | None = None
    python_created = False
    quarantine: Path | None = None
    stages: list[Path] = []
    link: Path | None = None
    swapped = False
    try:
        stable, python_created, quarantine = _prepare_python(backend, command_runner, env)
        frontend_stage, frontend_modules = _prepare_node_project(
            frontend,
            command_runner,
            env,
            browser_smoke=False,
        )
        stages.append(frontend_stage)
        zjw_stage, zjw_modules = _prepare_node_project(
            zjw,
            command_runner,
            env,
            browser_smoke=True,
        )
        stages.append(zjw_stage)
        link = _make_venv_link(backend, stable)
        _atomic_swap(
            (
                (backend / ".venv", link),
                (frontend / "node_modules", frontend_modules),
                (zjw / "node_modules", zjw_modules),
            )
        )
        swapped = True
        if quarantine is not None:
            _remove_path(quarantine)
        return BootstrapResult(stable / "bin" / "python", frontend / "node_modules", zjw / "node_modules")
    except BootstrapError:
        raise
    except Exception:
        raise BootstrapError("native dependency bootstrap failed") from None
    finally:
        if link is not None and not swapped:
            _remove_path(link)
        for stage in stages:
            _remove_path(stage)
        if not swapped and stable is not None and python_created:
            _remove_path(stable)
            if quarantine is not None and quarantine.exists():
                os.replace(quarantine, stable)


def _print_report(report: DoctorReport) -> None:
    for check in report.checks:
        print(f"[{'PASS' if check.ok else 'FAIL'}] {check.label}")
    if any(check.label == "backend/.env" and not check.ok for check in report.checks):
        print("Action: run scripts/native-env.sh init-env")
    if not report.ok:
        failed = sum(not check.ok for check in report.checks)
        print(f"Environment doctor found {failed} failing checks.")
    else:
        print("Environment doctor passed all checks.")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Mac native development environment")
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in ("doctor", "init-env", "bootstrap"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数执行 init-env/bootstrap/doctor 流程，失败只打印提示并返回 1。"""
    arguments = _build_parser().parse_args(argv)
    root = arguments.root.resolve()
    try:
        if arguments.command == "init-env":
            configured_source = os.environ.get("MATH_AGENT_RUNTIME_SOURCE")
            if configured_source is None:
                default_source = root / ".env.runtime"
                source = default_source if default_source.is_file() else None
            else:
                source = Path(configured_source)
            result = initialize_native_env(root / "backend" / ".env", source)
            if result.initialized_keys:
                print("Initialized native environment keys: " + ", ".join(result.initialized_keys))
            else:
                print("Native environment is already initialized.")
            return 0
        if arguments.command == "bootstrap":
            bootstrap_dependencies(root)
        report = run_doctor(root)
        _print_report(report)
        return 0 if report.ok else 1
    except (BootstrapError, FileNotFoundError, OSError, ValueError):
        print("Native development environment operation failed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
