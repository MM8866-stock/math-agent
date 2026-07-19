"""安全、跨平台的常规文件描述符边界。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import sys


class FileDescriptorValidationError(OSError):
    """文件描述符已关闭、不是普通文件或在调用期间发生变化。"""


def validate_regular_fd(file_fd: int) -> os.stat_result:
    """返回普通文件的当前 stat；其他 fd 一律转换为安全校验错误。"""

    try:
        file_stat = os.fstat(file_fd)
    except (OSError, TypeError, ValueError) as exc:
        raise FileDescriptorValidationError("file descriptor is not readable") from exc
    if not stat.S_ISREG(file_stat.st_mode):
        raise FileDescriptorValidationError("file descriptor is not a regular file")
    return file_stat


def fd_path(file_fd: int) -> Path:
    """返回当前平台可由文件库打开的 descriptor path。"""

    validate_regular_fd(file_fd)
    if sys.platform == "darwin":
        root = "/dev/fd"
    elif sys.platform.startswith("linux"):
        root = "/proc/self/fd"
    else:
        raise FileDescriptorValidationError("unsupported file descriptor platform")
    return Path(root) / str(file_fd)


def _same_file(before: os.stat_result, after: os.stat_result) -> bool:
    return (
        stat.S_ISREG(after.st_mode)
        and before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_size == after.st_size
    )


def _validate_unchanged(file_fd: int, before: os.stat_result) -> None:
    after = validate_regular_fd(file_fd)
    if not _same_file(before, after):
        raise FileDescriptorValidationError("file descriptor changed during operation")


@contextmanager
def verified_fd_path(file_fd: int) -> Iterator[Path]:
    """Yield a descriptor path and verify the same regular file on success."""

    before = validate_regular_fd(file_fd)
    path = fd_path(file_fd)
    try:
        yield path
    except BaseException:
        # Preserve the caller's stable business error when its operation fails.
        raise
    _validate_unchanged(file_fd, before)


def read_fd_bytes(file_fd: int, *, max_bytes: int | None = None) -> bytes:
    """Read the initial regular-file snapshot without changing its file offset."""

    before = validate_regular_fd(file_fd)
    if max_bytes is not None and (
        not isinstance(max_bytes, int) or max_bytes < 0 or before.st_size > max_bytes
    ):
        raise FileDescriptorValidationError("file descriptor exceeds read limit")

    chunks: list[bytes] = []
    offset = 0
    remaining = before.st_size
    while remaining:
        chunk = os.pread(file_fd, min(1024 * 1024, remaining), offset)
        if not chunk:
            break
        chunks.append(chunk)
        offset += len(chunk)
        remaining -= len(chunk)
    _validate_unchanged(file_fd, before)
    if offset != before.st_size:
        raise FileDescriptorValidationError("file descriptor read was incomplete")
    return b"".join(chunks)


def iter_fd_chunks(file_fd: int, *, chunk_size: int = 1024 * 1024) -> Iterator[bytes]:
    """Yield a repeatable descriptor snapshot without changing its file offset."""

    if not isinstance(chunk_size, int) or chunk_size <= 0:
        raise FileDescriptorValidationError("chunk size must be positive")
    before = validate_regular_fd(file_fd)
    offset = 0
    try:
        while offset < before.st_size:
            chunk = os.pread(file_fd, min(chunk_size, before.st_size - offset), offset)
            if not chunk:
                raise FileDescriptorValidationError("file descriptor read was incomplete")
            offset += len(chunk)
            yield chunk
        if offset != before.st_size:
            raise FileDescriptorValidationError("file descriptor read was incomplete")
    finally:
        _validate_unchanged(file_fd, before)


__all__ = [
    "FileDescriptorValidationError",
    "fd_path",
    "iter_fd_chunks",
    "read_fd_bytes",
    "validate_regular_fd",
    "verified_fd_path",
]
