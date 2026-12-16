"""本机组卷网凭据核验、安全持久化与受控 Playwright 浏览器子进程边界。"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from contextlib import suppress
import ctypes
from dataclasses import dataclass
import errno
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import stat
import struct
import subprocess
import sys
import threading
import time
from typing import Any, Literal
import uuid

from app.config import settings
from app.services.zjw.question_cookie import ZjwCookieError, file_version, resolve_backend_path
from app.services.zjw.script_runtime import REPO_ROOT, zjw_script_path

logger = logging.getLogger(__name__)

MAX_CREDENTIALS_FILE_BYTES = 4 * 1024
DEFAULT_RENEW_TIMEOUT_SECONDS = 65.0
DEFAULT_INTERACTIVE_LOGIN_TIMEOUT_SECONDS = 300.0
STREAM_VIEWPORT_WIDTH = 1024
STREAM_VIEWPORT_HEIGHT = 700
_MAX_FRAME_JPEG_BYTES = 2 * 1024 * 1024
_TERMINATE_GRACE_SECONDS = 2.0
_CONTROL_CHARS = frozenset(chr(code) for code in (*range(32), 127))
_ENV_ALLOWLIST = (
    "PATH",
    "HOME",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "TZ",
    "SSL_CERT_FILE",
    "PLAYWRIGHT_BROWSERS_PATH",
    "NODE_EXTRA_CA_CERTS",
    "DISPLAY",
    "WAYLAND_DISPLAY",
    "XDG_RUNTIME_DIR",
    "XAUTHORITY",
    "DBUS_SESSION_BUS_ADDRESS",
)
_VALID_OUTCOMES = frozenset({
    "renewed_from_profile",
    "renewed_by_password",
    "manual_required",
    "failed",
})
_SAFE_REASONS = frozenset({
    "captcha_required",
    "credentials_invalid",
    "credentials_unconfigured",
    "renew_failed",
    "untrusted_login_origin",
})
_VALID_LOGIN_OUTCOMES = frozenset({
    "authenticated",
    "cancelled",
    "timeout",
    "failed",
})
_SAFE_LOGIN_REASONS = frozenset({
    "window_closed",
    "login_timeout",
    "browser_launch_failed",
    "cookie_write_failed",
    "login_failed",
})

RenewalOutcome = Literal[
    "renewed_from_profile",
    "renewed_by_password",
    "manual_required",
    "failed",
]
InteractiveLoginOutcome = Literal[
    "authenticated",
    "cancelled",
    "timeout",
    "failed",
]


@dataclass(frozen=True)
class RenewalResult:
    """脱敏后的组卷网半自动续登执行结果。"""

    outcome: RenewalOutcome
    reason: str | None = None


@dataclass(frozen=True)
class InteractiveLoginResult:
    """脱敏后的组卷网网页交互登录执行结果。"""

    outcome: InteractiveLoginOutcome
    reason: str | None = None


_backend_relative_path = resolve_backend_path


def _has_symlink_ancestor(path: Path) -> bool:
    current = path
    while True:
        if current.is_symlink():
            return True
        if current.parent == current:
            return False
        current = current.parent


def has_control_chars(value: str) -> bool:
    """检查字符串是否包含 ASCII 控制字符。"""
    return any(ch in _CONTROL_CHARS for ch in value)


def _open_directory_no_symlinks(directory: Path, *, create: bool) -> int:
    """逐级以 O_NOFOLLOW 打开目录，绝不跟随任何符号链接组件。"""

    target = Path(os.path.normpath(directory))
    if not target.is_absolute():
        raise OSError("directory must be absolute")
    fd = os.open(target.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for component in target.parts[1:]:
            if create:
                try:
                    os.mkdir(component, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            next_fd = os.open(
                component,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                dir_fd=fd,
            )
            os.close(fd)
            fd = next_fd
        return fd
    except Exception:
        os.close(fd)
        raise


def ensure_private_directory(directory: Path) -> None:
    """安全确保本机私有父目录存在且路径链无符号链接。"""

    try:
        fd = _open_directory_no_symlinks(directory, create=True)
        os.close(fd)
    except OSError:
        raise ZjwCookieError("无法安全准备组卷网本机私有目录。") from None


def _resolve_credentials_target() -> Path:
    raw_path = str(settings.ZJW_CREDENTIALS_FILE or "").strip()
    if not raw_path:
        raise ZjwCookieError("未配置本机组卷网凭据文件路径。")
    return _backend_relative_path(raw_path)


def save_zjw_credentials(username: str, password: str) -> int:
    """通过 O_NOFOLLOW + 0600 原子写入本机凭据文件；绝不记录任何明文或路径。"""

    normalized_user = username.strip()
    if (
        not normalized_user
        or not password.strip()
        or has_control_chars(username)
        or has_control_chars(password)
    ):
        raise ZjwCookieError("组卷网账号或密码格式无效。")
    try:
        payload = (
            json.dumps(
                {"username": normalized_user, "password": password},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8")
    except UnicodeError:
        raise ZjwCookieError("组卷网账号或密码包含无效字符。") from None
    if len(payload) > MAX_CREDENTIALS_FILE_BYTES:
        raise ZjwCookieError("组卷网凭据数据超过本机文件大小上限。")

    target = _resolve_credentials_target()
    try:
        dir_fd = _open_directory_no_symlinks(target.parent, create=True)
    except OSError:
        raise ZjwCookieError("无法安全保存组卷网本机凭据。") from None

    temp_name = f".zjw-cred-{uuid.uuid4().hex}.tmp"
    created = False
    try:
        prev_mtime_ns: int | None = None
        try:
            existing = os.lstat(target.name, dir_fd=dir_fd)
        except FileNotFoundError:
            existing = None
        if existing is not None:
            if stat.S_ISLNK(existing.st_mode) or not stat.S_ISREG(existing.st_mode):
                raise ZjwCookieError("组卷网凭据文件路径不安全。")
            prev_mtime_ns = existing.st_mtime_ns

        tmp_fd = os.open(
            temp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=dir_fd,
        )
        created = True
        try:
            view = memoryview(payload)
            written = 0
            while written < len(payload):
                written += os.write(tmp_fd, view[written:])
            os.fchmod(tmp_fd, 0o600)
            os.fsync(tmp_fd)
        finally:
            os.close(tmp_fd)

        try:
            current = os.lstat(target.name, dir_fd=dir_fd)
        except FileNotFoundError:
            pass
        else:
            if stat.S_ISLNK(current.st_mode) or not stat.S_ISREG(current.st_mode):
                raise ZjwCookieError("组卷网凭据文件路径不安全。")

        os.replace(temp_name, target.name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        created = False
        final_info = os.lstat(target.name, dir_fd=dir_fd)
        final_mtime_ns = final_info.st_mtime_ns
        if prev_mtime_ns is not None and final_mtime_ns <= prev_mtime_ns:
            bumped_ns = prev_mtime_ns + 1_000_000
            os.utime(
                target.name,
                ns=(bumped_ns, bumped_ns),
                dir_fd=dir_fd,
                follow_symlinks=False,
            )
            final_mtime_ns = bumped_ns
        return final_mtime_ns
    except ZjwCookieError:
        raise
    except OSError:
        raise ZjwCookieError("无法安全保存组卷网本机凭据。") from None
    finally:
        if created:
            with suppress(OSError):
                os.unlink(temp_name, dir_fd=dir_fd)
        os.close(dir_fd)


def delete_zjw_credentials() -> bool:
    """安全清除本机凭据文件；不存在时幂等返回 False，拒绝符号链接。"""

    target = _resolve_credentials_target()
    if _has_symlink_ancestor(target):
        raise ZjwCookieError("组卷网凭据文件路径不安全。")
    try:
        dir_fd = _open_directory_no_symlinks(target.parent, create=False)
    except FileNotFoundError:
        return False
    except OSError:
        raise ZjwCookieError("组卷网凭据文件路径不安全。") from None

    try:
        try:
            info = os.lstat(target.name, dir_fd=dir_fd)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ZjwCookieError("组卷网凭据文件路径不安全。")
        os.unlink(target.name, dir_fd=dir_fd)
        return True
    except ZjwCookieError:
        raise
    except OSError:
        raise ZjwCookieError("无法安全清除组卷网本机凭据。") from None
    finally:
        os.close(dir_fd)


def credentials_status() -> tuple[bool, int | None, Path | None]:
    """仅核验本机 0600 凭据文件是否安全可用，绝不向上游返回账号或密码。"""

    raw_path = str(settings.ZJW_CREDENTIALS_FILE or "").strip()
    if not raw_path:
        return False, None, None
    target = _backend_relative_path(raw_path)
    if _has_symlink_ancestor(target):
        return False, None, None
    try:
        info = os.lstat(target)
    except OSError:
        return False, None, None
    if (
        stat.S_ISLNK(info.st_mode)
        or not stat.S_ISREG(info.st_mode)
        or stat.S_IMODE(info.st_mode) != 0o600
        or info.st_size <= 0
        or info.st_size > MAX_CREDENTIALS_FILE_BYTES
    ):
        return False, None, None
    try:
        fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return False, None, None
    try:
        opened = os.fstat(fd)
        if (
            file_version(opened) != file_version(info)
            or not stat.S_ISREG(opened.st_mode)
            or stat.S_IMODE(opened.st_mode) != 0o600
        ):
            return False, None, None
        chunks: list[bytes] = []
        remaining = MAX_CREDENTIALS_FILE_BYTES + 1
        while remaining > 0:
            block = os.read(fd, min(4096, remaining))
            if not block:
                break
            chunks.append(block)
            remaining -= len(block)
        raw_bytes = b"".join(chunks)
    except OSError:
        return False, None, None
    finally:
        os.close(fd)
    if len(raw_bytes) > MAX_CREDENTIALS_FILE_BYTES:
        return False, None, None
    try:
        payload = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeError, ValueError, RecursionError):
        return False, None, None
    if not isinstance(payload, dict):
        return False, None, None
    username = payload.get("username")
    password = payload.get("password")
    if (
        not isinstance(username, str)
        or not isinstance(password, str)
        or not username.strip()
        or not password.strip()
        or has_control_chars(username.strip())
        or has_control_chars(password)
    ):
        return False, None, None
    return True, opened.st_mtime_ns, target


def resolve_browser_profile_dir() -> Path:
    """解析本机持久化浏览器档案目录（仅返回规范路径，不接触私密文件）。"""

    raw_dir = str(settings.ZJW_BROWSER_PROFILE_DIR or "").strip()
    if raw_dir:
        return _backend_relative_path(raw_dir)
    return REPO_ROOT / ".runtime" / "zjw-browser-profile"


def _minimal_subprocess_env() -> dict[str, str]:
    env = {key: value for key in _ENV_ALLOWLIST if (value := os.environ.get(key))}
    if "PATH" not in env:
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
    return env


def _profile_dir_candidates(profile_dir: Path | None) -> tuple[str, ...]:
    if profile_dir is None:
        return ()
    candidates: list[str] = []
    for candidate in (
        os.path.normpath(str(profile_dir)),
        os.path.realpath(str(profile_dir)),
    ):
        cleaned = candidate.rstrip("/") or "/"
        if cleaned not in candidates:
            candidates.append(cleaned)
    return tuple(candidates)


_CTL_KERN = 1
_KERN_PROCARGS2 = 49
_MACOS_LIBC: ctypes.CDLL | None = None


def _get_macos_libc() -> ctypes.CDLL | None:
    global _MACOS_LIBC
    if _MACOS_LIBC is not None:
        return _MACOS_LIBC
    try:
        libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
        sysctl = libc.sysctl
        sysctl.argtypes = [
            ctypes.POINTER(ctypes.c_int),
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.c_void_p,
            ctypes.c_size_t,
        ]
        sysctl.restype = ctypes.c_int
        _MACOS_LIBC = libc
    except OSError:
        return None
    return _MACOS_LIBC


def _read_darwin_procargs2_argv(pid: int) -> list[str] | None:
    libc = _get_macos_libc()
    if libc is None:
        return None
    mib = (ctypes.c_int * 3)(_CTL_KERN, _KERN_PROCARGS2, pid)
    size = ctypes.c_size_t(0)
    if libc.sysctl(mib, 3, None, ctypes.byref(size), None, 0) != 0 or size.value <= 4:
        return None
    buf_size = max(size.value + 1024, 4096)
    raw = b""
    for _ in range(2):
        buf = ctypes.create_string_buffer(buf_size)
        actual_size = ctypes.c_size_t(buf_size)
        if libc.sysctl(mib, 3, buf, ctypes.byref(actual_size), None, 0) == 0:
            raw = buf.raw[: actual_size.value]
            break
        if ctypes.get_errno() == errno.ENOMEM:
            buf_size *= 2
            continue
        return None
    if len(raw) <= 4:
        return None
    argc = struct.unpack_from("i", raw, 0)[0]
    if argc <= 0:
        return None
    nul = raw.find(b"\x00", 4)
    if nul == -1:
        return None
    pos = nul + 1
    while pos < len(raw) and raw[pos] == 0:
        pos += 1
    argv: list[str] = []
    for _ in range(argc):
        end = raw.find(b"\x00", pos)
        if end == -1:
            break
        argv.append(raw[pos:end].decode("utf-8", errors="surrogateescape"))
        pos = end + 1
    return argv if argv else None


def _read_process_argv(pid: int) -> list[str] | None:
    if pid <= 0:
        return None
    if sys.platform == "darwin":
        return _read_darwin_procargs2_argv(pid)
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return None
        parts = [item.decode("utf-8", errors="surrogateescape") for item in raw.split(b"\x00")]
        while parts and parts[-1] == "":
            parts.pop()
        return parts or None
    return None


def _argv_matches_profile_dir(argv: list[str], candidates: tuple[str, ...]) -> bool:
    if not argv:
        return False
    if not any("chrom" in arg.lower() or "playwright" in arg.lower() for arg in argv):
        return False
    candidate_set = set(candidates)
    for idx, arg in enumerate(argv):
        if arg.startswith("--user-data-dir="):
            raw_dir = arg.split("=", 1)[1]
        elif arg == "--user-data-dir" and idx + 1 < len(argv):
            raw_dir = argv[idx + 1]
        else:
            continue
        if not raw_dir:
            continue
        normalized = os.path.normpath(raw_dir).rstrip("/") or "/"
        if normalized in candidate_set:
            return True
        real = os.path.realpath(raw_dir).rstrip("/") or "/"
        if real in candidate_set:
            return True
    return False


def _find_browser_pgids_for_profile(profile_dir: Path | None) -> set[int]:
    candidates = _profile_dir_candidates(profile_dir)
    if not candidates:
        return set()
    try:
        proc = subprocess.run(
            ["ps", "-axww", "-o", "pid=,pgid=,args="],
            capture_output=True,
            text=True,
            timeout=3.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return set()
    if proc.returncode != 0 or not proc.stdout:
        return set()
    own_pid = os.getpid()
    own_pgid = os.getpgrp()
    pgids: set[int] = set()
    for raw_line in proc.stdout.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        args_preview = parts[2]
        if "--user-data-dir" not in args_preview:
            continue
        lowered_preview = args_preview.lower()
        if "chrom" not in lowered_preview and "playwright" not in lowered_preview:
            continue
        try:
            pid = int(parts[0])
            pgid = int(parts[1])
        except ValueError:
            continue
        if pid <= 0 or pgid <= 0 or pid == own_pid or pgid == own_pgid:
            continue
        argv = _read_process_argv(pid)
        if argv and _argv_matches_profile_dir(argv, candidates):
            pgids.add(pgid)
    return pgids


def _pgid_alive(pgid: int) -> bool:
    if pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _terminate_pgids(pgids: set[int]) -> None:
    targets = {pgid for pgid in pgids if pgid > 0 and pgid != os.getpgrp()}
    if not targets:
        return
    for pgid in targets:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGTERM)
    deadline = time.monotonic() + _TERMINATE_GRACE_SECONDS
    while time.monotonic() < deadline:
        targets = {pgid for pgid in targets if _pgid_alive(pgid)}
        if not targets:
            return
        time.sleep(0.05)
    for pgid in targets:
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(pgid, signal.SIGKILL)


def _close_proc_pipes(proc: subprocess.Popen[str]) -> None:
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None:
            with suppress(OSError, ValueError):
                stream.close()


def _terminate_process_group(
    proc: subprocess.Popen[str],
    *,
    profile_dir: Path | None = None,
) -> None:
    if proc.stdin is not None:
        with suppress(OSError, ValueError):
            proc.stdin.close()
    pgids: set[int] = set()
    if proc.pid > 0:
        pgids.add(proc.pid)
    pgids.update(_find_browser_pgids_for_profile(profile_dir))
    if not pgids:
        return
    _terminate_pgids(pgids)
    with suppress(subprocess.TimeoutExpired, OSError):
        proc.wait(timeout=_TERMINATE_GRACE_SECONDS)
    remaining = _find_browser_pgids_for_profile(profile_dir)
    if remaining:
        _terminate_pgids(remaining)


def terminate_zjw_interactive_login_process(
    proc: subprocess.Popen[str],
    *,
    profile_dir: Path | None = None,
) -> None:
    """清理交互登录子进程及其进程组和独立 Chromium 进程组。"""

    _terminate_process_group(proc, profile_dir=profile_dir)
    _close_proc_pipes(proc)


def _parse_json_outcome(
    stdout: str,
    *,
    valid_outcomes: frozenset[str],
    safe_reasons: frozenset[str],
    default_reason: str,
) -> tuple[str, str | None]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    if not lines:
        return "failed", default_reason
    try:
        payload = json.loads(lines[-1])
    except (ValueError, RecursionError):
        return "failed", default_reason
    if not isinstance(payload, dict):
        return "failed", default_reason
    outcome = payload.get("outcome")
    if outcome not in valid_outcomes:
        return "failed", default_reason
    raw_reason = payload.get("reason")
    reason: str | None
    if raw_reason is None:
        reason = None
    elif isinstance(raw_reason, str) and raw_reason in safe_reasons:
        reason = raw_reason
    else:
        reason = default_reason
    return outcome, reason


def _parse_renewal_stdout(stdout: str) -> RenewalResult:
    outcome, reason = _parse_json_outcome(
        stdout,
        valid_outcomes=_VALID_OUTCOMES,
        safe_reasons=_SAFE_REASONS,
        default_reason="renew_failed",
    )
    return RenewalResult(outcome=outcome, reason=reason)  # type: ignore[arg-type]


def _parse_interactive_login_stdout(stdout: str) -> InteractiveLoginResult:
    outcome, reason = _parse_json_outcome(
        stdout,
        valid_outcomes=_VALID_LOGIN_OUTCOMES,
        safe_reasons=_SAFE_LOGIN_REASONS,
        default_reason="login_failed",
    )
    return InteractiveLoginResult(outcome=outcome, reason=reason)  # type: ignore[arg-type]


def _resolve_cookie_and_profile(cookie_path: Path, profile_dir: Path) -> tuple[Path, Path]:
    resolved_cookie_path = (
        cookie_path if cookie_path.is_absolute() else _backend_relative_path(str(cookie_path))
    )
    resolved_profile_dir = (
        profile_dir if profile_dir.is_absolute() else _backend_relative_path(str(profile_dir))
    )
    return resolved_cookie_path, resolved_profile_dir


def run_zjw_cookie_renewal(
    *,
    cookie_path: Path,
    credentials_path: Path | None,
    profile_dir: Path,
    timeout_seconds: float = DEFAULT_RENEW_TIMEOUT_SECONDS,
) -> RenewalResult:
    """在独立进程组与白名单环境变量中调用 Node Playwright 续登脚本。"""

    node_bin = shutil.which("node") or "node"
    script = zjw_script_path("renew-cookie.mjs")
    resolved_cookie_path, resolved_profile_dir = _resolve_cookie_and_profile(
        cookie_path, profile_dir,
    )
    command = [
        node_bin,
        str(script),
        "--json",
        "--cookie-file",
        str(resolved_cookie_path),
        "--profile-dir",
        str(resolved_profile_dir),
    ]
    if credentials_path is not None:
        resolved_cred_path = (
            credentials_path
            if credentials_path.is_absolute()
            else _backend_relative_path(str(credentials_path))
        )
        command.extend(["--credentials-file", str(resolved_cred_path)])
    else:
        command.append("--no-credentials")

    try:
        proc = subprocess.Popen(
            command,
            cwd=str(REPO_ROOT),
            env=_minimal_subprocess_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError:
        return RenewalResult(outcome="failed", reason="renew_failed")

    try:
        stdout, _ = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _terminate_process_group(proc, profile_dir=resolved_profile_dir)
        try:
            proc.communicate(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            logger.warning("组卷网自动续登子进程超时中止后等待管道关闭失败")
        return RenewalResult(outcome="failed", reason="renew_failed")
    except Exception:
        _terminate_process_group(proc, profile_dir=resolved_profile_dir)
        return RenewalResult(outcome="failed", reason="renew_failed")

    if proc.returncode != 0:
        _terminate_process_group(proc, profile_dir=resolved_profile_dir)
    return _parse_renewal_stdout(stdout or "")


def start_zjw_interactive_login_process(
    *,
    cookie_path: Path,
    profile_dir: Path,
    timeout_seconds: float = DEFAULT_INTERACTIVE_LOGIN_TIMEOUT_SECONDS,
    stream: bool = True,
) -> subprocess.Popen[str]:
    """在独立进程组中拉起受控持久化 Playwright 登录进程（默认启用无头推流，非阻塞）。"""

    node_bin = shutil.which("node") or "node"
    script = zjw_script_path("login-cookie.mjs")
    resolved_cookie_path, resolved_profile_dir = _resolve_cookie_and_profile(
        cookie_path, profile_dir,
    )
    timeout_ms = max(1_000, min(600_000, int(timeout_seconds * 1000)))
    command = [
        node_bin,
        str(script),
        "--auto",
        "--json",
        "--watch-stdin",
        "--out",
        str(resolved_cookie_path),
        "--profile",
        str(resolved_profile_dir),
        "--timeout-ms",
        str(timeout_ms),
    ]
    if stream:
        command.append("--stream")
    return subprocess.Popen(
        command,
        cwd=str(REPO_ROOT),
        env=_minimal_subprocess_env(),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
        start_new_session=True,
    )


def send_zjw_interactive_login_command(
    proc: subprocess.Popen[str],
    command: dict[str, Any],
) -> bool:
    """向运行中的交互登录子进程写入单行 NDJSON 指令（绝不记录明文）。"""

    if proc.poll() is not None or proc.stdin is None:
        return False
    try:
        line = json.dumps(command, ensure_ascii=False, separators=(",", ":")) + "\n"
        proc.stdin.write(line)
        proc.stdin.flush()
        return True
    except (OSError, ValueError, TypeError):
        return False


def wait_zjw_interactive_login_process(
    proc: subprocess.Popen[str],
    *,
    profile_dir: Path | None = None,
    timeout_seconds: float = DEFAULT_INTERACTIVE_LOGIN_TIMEOUT_SECONDS + 15.0,
    on_frame: Callable[[bytes, int, int], None] | None = None,
) -> InteractiveLoginResult:
    """等待交互登录进程退出（支持实时消费流式 JPEG 帧），超时或异常时强制清理进程组。"""

    if on_frame is None:
        try:
            # 保持 stdin 开启直至子进程结束，使 --watch-stdin 仅在后端异常崩溃或主动终止时触发清理。
            proc.wait(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            _terminate_process_group(proc, profile_dir=profile_dir)
            _close_proc_pipes(proc)
            return InteractiveLoginResult(outcome="timeout", reason="login_timeout")
        except Exception:
            _terminate_process_group(proc, profile_dir=profile_dir)
            _close_proc_pipes(proc)
            return InteractiveLoginResult(outcome="failed", reason="login_failed")

        stdout = ""
        if proc.stdout is not None:
            with suppress(OSError, ValueError):
                stdout = proc.stdout.read()
        _close_proc_pipes(proc)
        _terminate_process_group(proc, profile_dir=profile_dir)
        return _parse_interactive_login_stdout(stdout)

    timed_out = threading.Event()

    def _on_watchdog_timeout() -> None:
        timed_out.set()
        _terminate_process_group(proc, profile_dir=profile_dir)

    timer = threading.Timer(timeout_seconds, _on_watchdog_timeout)
    timer.daemon = True
    timer.start()
    result_payload: str | None = None
    try:
        if proc.stdout is not None:
            for raw_line in proc.stdout:
                line = raw_line.strip()
                if not line or len(line) > (_MAX_FRAME_JPEG_BYTES * 2):
                    continue
                try:
                    msg = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(msg, dict):
                    continue
                msg_type = msg.get("type")
                if msg_type == "frame":
                    data_b64 = msg.get("data")
                    if not isinstance(data_b64, str) or not data_b64:
                        continue
                    try:
                        jpeg_bytes = base64.b64decode(data_b64, validate=True)
                    except (binascii.Error, ValueError):
                        continue
                    if (
                        len(jpeg_bytes) < 4
                        or len(jpeg_bytes) > _MAX_FRAME_JPEG_BYTES
                        or not jpeg_bytes.startswith(b"\xff\xd8")
                    ):
                        continue
                    raw_w = msg.get("width")
                    raw_h = msg.get("height")
                    width = (
                        raw_w
                        if isinstance(raw_w, int) and 64 <= raw_w <= 4096
                        else STREAM_VIEWPORT_WIDTH
                    )
                    height = (
                        raw_h
                        if isinstance(raw_h, int) and 64 <= raw_h <= 4096
                        else STREAM_VIEWPORT_HEIGHT
                    )
                    with suppress(Exception):
                        on_frame(jpeg_bytes, width, height)
                elif msg_type == "result" or "outcome" in msg:
                    result_payload = line
        proc.wait(timeout=2.0)
    except subprocess.TimeoutExpired:
        timed_out.set()
        _terminate_process_group(proc, profile_dir=profile_dir)
    except Exception:
        if not timed_out.is_set():
            _terminate_process_group(proc, profile_dir=profile_dir)
            return InteractiveLoginResult(outcome="failed", reason="login_failed")
    finally:
        timer.cancel()
        _close_proc_pipes(proc)
        _terminate_process_group(proc, profile_dir=profile_dir)

    if timed_out.is_set():
        return InteractiveLoginResult(outcome="timeout", reason="login_timeout")
    if result_payload is not None:
        return _parse_interactive_login_stdout(result_payload)
    return InteractiveLoginResult(outcome="failed", reason="login_failed")
