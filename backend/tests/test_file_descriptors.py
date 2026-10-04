"""Cross-platform file descriptor path and identity checks."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.utils import file_descriptors
from app.utils.file_descriptors import (
    FileDescriptorValidationError,
    fd_path,
    read_fd_bytes,
    validate_regular_fd,
    verified_fd_path,
)


def test_fd_path_selects_platform_descriptor_directory(tmp_path, monkeypatch):
    """校验 fd 路径按平台选择 /dev/fd 或 /proc/self/fd。"""
    file_fd = _open_file(tmp_path / "value.bin", b"value")
    try:
        monkeypatch.setattr(file_descriptors.sys, "platform", "darwin")
        assert fd_path(file_fd) == Path(f"/dev/fd/{file_fd}")

        monkeypatch.setattr(file_descriptors.sys, "platform", "linux")
        assert fd_path(file_fd) == Path(f"/proc/self/fd/{file_fd}")
    finally:
        os.close(file_fd)


def test_verified_fd_path_reads_the_open_inode_after_original_path_is_replaced(tmp_path):
    """校验原路径被替换后仍能通过 fd 读到原始 inode 内容。"""
    original = tmp_path / "value.bin"
    file_fd = _open_file(original, b"original")
    replacement = tmp_path / "replacement.bin"
    replacement.write_bytes(b"replacement")
    os.replace(replacement, original)
    try:
        with verified_fd_path(file_fd) as descriptor_path:
            assert descriptor_path.read_bytes() == b"original"
    finally:
        os.close(file_fd)

    assert original.read_bytes() == b"replacement"


def test_validate_regular_fd_rejects_closed_and_directory_descriptors(tmp_path):
    """校验已关闭的 fd 与目录 fd 都被判为非法。"""
    closed_fd = _open_file(tmp_path / "closed.bin", b"value")
    os.close(closed_fd)
    with pytest.raises(FileDescriptorValidationError):
        validate_regular_fd(closed_fd)

    directory_fd = os.open(tmp_path, os.O_RDONLY)
    try:
        with pytest.raises(FileDescriptorValidationError):
            validate_regular_fd(directory_fd)
    finally:
        os.close(directory_fd)


def test_read_fd_bytes_supports_empty_files_and_preserves_offset(tmp_path):
    """校验读 fd 支持空文件并保持文件偏移。"""
    empty_fd = _open_file(tmp_path / "empty.bin", b"")
    value_fd = _open_file(tmp_path / "value.bin", b"abcdef")
    try:
        assert read_fd_bytes(empty_fd) == b""
        os.lseek(value_fd, 3, os.SEEK_SET)
        assert read_fd_bytes(value_fd, max_bytes=6) == b"abcdef"
        assert os.lseek(value_fd, 0, os.SEEK_CUR) == 3
        with pytest.raises(FileDescriptorValidationError):
            read_fd_bytes(value_fd, max_bytes=5)
    finally:
        os.close(empty_fd)
        os.close(value_fd)


def test_iter_fd_chunks_replays_from_zero_and_preserves_offset(tmp_path):
    """校验分块读取每次从 0 重放并保持偏移。"""
    file_fd = _open_file(tmp_path / "value.bin", b"abcdefghij")
    try:
        os.lseek(file_fd, 4, os.SEEK_SET)
        first = b"".join(
            file_descriptors.iter_fd_chunks(file_fd, chunk_size=3)
        )
        second = b"".join(
            file_descriptors.iter_fd_chunks(file_fd, chunk_size=4)
        )

        assert first == b"abcdefghij"
        assert second == first
        assert os.lseek(file_fd, 0, os.SEEK_CUR) == 4
    finally:
        os.close(file_fd)


def test_verified_fd_path_rejects_size_and_inode_changes(tmp_path):
    """校验文件大小或 inode 变化时 fd 路径校验失败。"""
    size_fd = _open_file(tmp_path / "size.bin", b"before")
    try:
        with pytest.raises(FileDescriptorValidationError):
            with verified_fd_path(size_fd):
                os.ftruncate(size_fd, 0)
    finally:
        os.close(size_fd)

    inode_fd = _open_file(tmp_path / "inode.bin", b"first")
    replacement_fd = _open_file(tmp_path / "other.bin", b"second")
    try:
        with pytest.raises(FileDescriptorValidationError):
            with verified_fd_path(inode_fd):
                os.dup2(replacement_fd, inode_fd)
    finally:
        os.close(inode_fd)
        os.close(replacement_fd)


def _open_file(path: Path, content: bytes) -> int:
    file_fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    if content:
        os.write(file_fd, content)
        os.fsync(file_fd)
    os.lseek(file_fd, 0, os.SEEK_SET)
    return file_fd
