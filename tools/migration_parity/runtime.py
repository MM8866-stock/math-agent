"""step5 共享控制面：锁、控制文件与有启动身份的执行标记。"""
import fcntl
import os
import re
import stat
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path

from .evidence import open_directory, read_document
from .format import canonical_bytes
from .model import ToolError
from .security import safe_projection


def _name(value: str) -> str:
    if (type(value) is not str or value in ("", ".", "..")
            or "/" in value or "\\" in value or re.search(r"[\x00-\x1f\x7f]", value)):
        raise ToolError("UNSAFE_FILE_PATH")
    return value


def _existing(parent: int, name: str) -> bool:
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    except OSError:
        raise ToolError("FILE_ACCESS_ERROR") from None
    if not stat.S_ISREG(info.st_mode):
        raise ToolError("INVALID_CONTROL_FILE")
    return True


@contextmanager
def runtime_lock(directory: Path):
    """同一 runtime 的 claim/reset/destroy 短期互斥；不跟随目录与锁文件链接。"""
    with open_directory(Path(directory)) as parent:
        try:
            descriptor = os.open(".runtime.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
        except OSError:
            raise ToolError("RUNTIME_LOCK_FAILED") from None
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
                raise ToolError("INVALID_RUNTIME_LOCK")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ToolError("RUNTIME_BUSY") from None
            except OSError:
                raise ToolError("RUNTIME_LOCK_FAILED") from None
            try:
                yield
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        finally:
            os.close(descriptor)


def read_control(directory: Path, name: str) -> object:
    """读取控制目录下指定名称的 JSON 控制文件。"""
    return read_document(Path(directory) / _name(name))


def write_control(directory: Path, name: str, value: object, *, exclusive: bool = False) -> None:
    """调用方持锁；安全编码后从同目录发布，不覆盖链接或特殊文件。"""
    _name(name)
    projected, issues = safe_projection(value, set())
    if issues:
        raise ToolError("SECRET_EXPOSURE")
    raw = canonical_bytes(projected) + b"\n"
    with open_directory(Path(directory)) as parent:
        present = _existing(parent, name)
        if present and exclusive:
            raise ToolError("OUTPUT_EXISTS")
        temporary = ".parity-control-" + uuid.uuid4().hex
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                                 0o600, dir_fd=parent)
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if exclusive:
                os.link(temporary, name, src_dir_fd=parent, dst_dir_fd=parent, follow_symlinks=False)
            else:
                if present:
                    _existing(parent, name)
                os.replace(temporary, name, src_dir_fd=parent, dst_dir_fd=parent)
        except FileExistsError:
            raise ToolError("OUTPUT_EXISTS") from None
        except OSError:
            raise ToolError("OUTPUT_WRITE_FAILED") from None
        finally:
            try:
                os.unlink(temporary, dir_fd=parent)
            except FileNotFoundError:
                pass


def remove_control(directory: Path, name: str) -> None:
    """删除控制文件；文件不存在时静默返回，删除失败抛 FILE_ACCESS_ERROR。"""
    _name(name)
    with open_directory(Path(directory)) as parent:
        if _existing(parent, name):
            try:
                os.unlink(name, dir_fd=parent)
            except OSError:
                raise ToolError("FILE_ACCESS_ERROR") from None


def read_active(directory: Path) -> dict | None:
    """读取并严格校验 .active 标记，文件不存在时返回 None。"""
    with open_directory(Path(directory)) as parent:
        if not _existing(parent, ".active"):
            return None
    value = read_control(directory, ".active")
    if (type(value) is not dict or value.keys() != {"schema_version", "prepare_id", "ticket_file", "pid", "start_id"}
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or type(value["prepare_id"]) is not str or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", value["prepare_id"])
            or type(value["ticket_file"]) is not str or not value["ticket_file"].endswith(".json")
            or _name(value["ticket_file"]) != value["ticket_file"]
            or type(value["pid"]) is not int or value["pid"] <= 0
            or type(value["start_id"]) is not str or not value["start_id"].strip()
            or len(value["start_id"]) > 128):
        raise ToolError("INVALID_ACTIVE_MARKER")
    return value


def ensure_inactive(directory: Path) -> None:
    """若存在 .active 标记则抛 CASE_ACTIVE，阻止同一 runtime 并发准备。"""
    if read_active(directory) is not None:
        raise ToolError("CASE_ACTIVE")


def process_identity(pid: int) -> str | None:
    """同一 PID 的启动时刻；不存在返回 None，读取失败不推断为已退出。"""
    if type(pid) is not int or pid <= 0:
        raise ToolError("INVALID_PROCESS_ID")
    try:
        result = subprocess.run(["ps", "-p", str(pid), "-o", "lstart="], capture_output=True,
                                text=True, timeout=5, check=False, env={"PATH": "/usr/bin:/bin"})
    except (OSError, subprocess.TimeoutExpired):
        raise ToolError("PROCESS_CHECK_FAILED") from None
    if result.returncode == 1 and not result.stdout.strip():
        return None
    if result.returncode != 0 or not result.stdout.strip():
        raise ToolError("PROCESS_CHECK_FAILED")
    return result.stdout.strip()


def active_process_alive(active: dict) -> bool:
    """判断 .active 记录的 PID 启动时刻是否仍与当前进程一致。"""
    return process_identity(active["pid"]) == active["start_id"]
