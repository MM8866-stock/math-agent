"""S1-05 专属 RPC 故障开关：只在隔离测试进程里由环境变量开启。

未设置 `PYTHON_RPC_FAULT_DIR` 时所有函数立即返回，不读文件、不写文件、不改响应，
生产路径与没有本模块时完全一致。开启后只允许固定的暂停点与固定的失败模式：
暂停点最多等 10 秒或等释放文件；失败模式只影响本条 RPC 的 status/trailer，
不写数据库、不读业务表、不派发任务，也不把 JWT/DSN/异常文本写进事件文件。

该开关是测试设施，不是安全边界：能设置本进程环境变量的一方本来就能改进程行为。
"""
import asyncio
import json
import os
import time
from pathlib import Path

import grpc
from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc.codec import json_to_wire
from app.rpc.errors import TRAILER

GATE_SECONDS = 10.0
POLL_SECONDS = 0.05
MAX_EVENTS = 400
PAUSE_MODES = {
    "pause_after_auth": "after_auth",
    "pause_before_query": "before_query",
    "pause_before_encode": "before_encode",
}
ABORT_MODES = frozenset({"cancel", "corrupt_detail", "oversize_detail", "unknown_detail"})
MODES = frozenset({""}) | frozenset(PAUSE_MODES) | ABORT_MODES


def _directory():
    """返回已开启的故障目录；未开启返回 None，非法配置 fail closed。"""
    raw = os.environ.get("PYTHON_RPC_FAULT_DIR")
    if not raw:
        return None
    path = Path(raw)
    if (not path.is_absolute() or path.is_symlink() or ".." in path.parts
            or not path.is_dir() or path.resolve() != path):
        raise ValueError("RPC_FAULT_DIR")
    return path


def enabled():
    """返回故障开关是否已由环境变量开启。"""
    return bool(os.environ.get("PYTHON_RPC_FAULT_DIR"))


def _mode_file(directory):
    """可选的文件式模式开关：只给隔离测试用，读取有界且拒绝符号链接。"""
    path = directory / "mode"
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        raise ValueError("RPC_FAULT_MODE") from None
    try:
        with os.fdopen(fd, "rb") as stream:
            raw = stream.read(65)
    except Exception:
        raise ValueError("RPC_FAULT_MODE") from None
    if len(raw) > 64:
        raise ValueError("RPC_FAULT_MODE")
    return raw.decode("utf-8", "strict").strip()


def mode():
    """模式优先取故障目录里的 mode 文件，否则取环境变量；非法值一律 fail closed。"""
    directory = _directory()
    value = _mode_file(directory) if directory is not None else None
    if value is None:
        value = os.environ.get("PYTHON_RPC_FAULT", "")
    if value not in MODES:
        raise ValueError("RPC_FAULT_MODE")
    if value in PAUSE_MODES or value in ABORT_MODES:
        if directory is None:
            raise ValueError("RPC_FAULT_DIR")
    return value


def pending_abort():
    """纯查询：本进程是否配置了固定的失败模式（不做 I/O、不 abort）。"""
    return mode() in ABORT_MODES


def note(event):
    """记录一条有界测试事件；未开启时不产生任何文件写入。"""
    directory = _directory()
    if directory is None:
        return
    path = directory / "events.jsonl"
    if path.is_symlink():
        raise ValueError("RPC_FAULT_EVENT")
    line = json.dumps({"event": str(event), "at": round(time.monotonic(), 3)},
                      separators=(",", ":"), sort_keys=True) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "a", encoding="utf-8") as stream:
            stream.write(line)
            stream.flush()
            os.fsync(stream.fileno())
    except Exception:
        raise ValueError("RPC_FAULT_EVENT") from None


async def gate(point):
    """在指定暂停点等待释放文件、调用方取消或 10 秒上限。"""
    current = mode()
    if PAUSE_MODES.get(current) != point:
        return
    directory = _directory()
    if directory is None:
        raise ValueError("RPC_FAULT_DIR")
    release = directory / (point + ".release")
    note("gate_reached:" + point)
    deadline = time.monotonic() + GATE_SECONDS
    try:
        while not release.exists():
            if time.monotonic() >= deadline:
                note("gate_timeout:" + point)
                return
            await asyncio.sleep(POLL_SECONDS)
        note("gate_released:" + point)
    except asyncio.CancelledError:
        note("gate_cancelled:" + point)
        raise


def _detail(code, message, details=None):
    detail = pb.BusinessErrorDetail(version=1, code=code, message=message)
    detail.request_id.null_value = 0
    if details is not None:
        detail.details.CopyFrom(json_to_wire(details))
    return detail


async def abort_fault(context):
    """执行固定失败模式的 abort；调用方必须先确认 pending_abort()。"""
    current = mode()
    if current == "cancel":
        await context.abort(grpc.StatusCode.CANCELLED, "RPC cancelled")
    elif current == "corrupt_detail":
        await context.abort(grpc.StatusCode.INVALID_ARGUMENT, "RPC detail fault",
                            trailing_metadata=((TRAILER, b"\xff" * 8),))
    elif current == "oversize_detail":
        detail = _detail("RESOURCE_NOT_FOUND", "Import job not found", {"padding": "x" * 9000})
        raw = detail.SerializeToString(deterministic=True)
        if len(raw) <= 8192:
            raise ValueError("RPC_FAULT_DETAIL")
        await context.abort(grpc.StatusCode.NOT_FOUND, "RPC detail fault",
                            trailing_metadata=((TRAILER, raw),))
    elif current == "unknown_detail":
        detail = _detail("NO_SUCH_BUSINESS_CODE", "Import job not found")
        await context.abort(grpc.StatusCode.NOT_FOUND, "RPC detail fault",
                            trailing_metadata=((TRAILER, detail.SerializeToString(deterministic=True)),))
    else:
        raise ValueError("RPC_FAULT_MODE")
