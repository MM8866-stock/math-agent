"""整页预览的可丢弃本地缓存；授权和源 PDF 校验仍由调用方负责。"""

from __future__ import annotations

import errno
import fcntl
import hashlib
import json
import logging
import os
import re
import stat
import struct
import time
import uuid
from collections.abc import Callable

import pymupdf

from app.config import settings

logger = logging.getLogger(__name__)

# 固定服务端命名空间，不接受 storage_key、用户路径或客户端声称的 PDF 摘要。
_CACHE_DIRECTORY = "page-preview-cache"
# 改动渲染语义（旋转、颜色、标注等）时必须升级，不能复用旧算法生成的图片。
_RENDER_VERSION = "page-preview-v1"
_MAGIC = b"MPREVIEW\x01"
_HEADER_BYTES = len(_MAGIC) + 64  # key SHA256 + 原始 PNG SHA256，均为二进制摘要。
_MAX_CACHE_BYTES = 512 * 1024 * 1024
_MAX_CACHE_ENTRIES = 4096
_MAX_IDLE_SECONDS = 7 * 24 * 60 * 60
_MAINTENANCE_INTERVAL = 60
_LOCK_SHARDS = 16  # 固定锁文件数，避免每个 PDF/页码遗留一个锁文件。
_MAX_SCAN_ENTRIES = 8192
_ENTRY_NAME = re.compile(r"[0-9a-f]{64}\.cache\Z")
_TEMP_NAME = re.compile(r"\.tmp-[0-9a-f]{32}\Z")
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def _cache_key(pdf_bytes: bytes, page_no: int, *, dpi: int, max_pixels: int, max_image_bytes: int) -> str:
    parameters = {
        "pdf_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "page_no": page_no,
        "dpi": dpi,
        "matrix": [1, 0, 0, 1, 0, 0],  # get_pixmap 默认矩阵；传 dpi 时由 PyMuPDF 按 dpi 缩放。
        "alpha": False,
        "colorspace": "DeviceRGB",
        "annots": True,
        "clip": None,
        "format": "png",
        "render_version": _RENDER_VERSION,
        "pymupdf_version": pymupdf.VersionBind,
        "mupdf_version": pymupdf.VersionFitz,
        "max_pixels": max_pixels,
        "max_image_bytes": max_image_bytes,
    }
    return hashlib.sha256(json.dumps(parameters, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _open_directory() -> int:
    # 与导入资产一样拒绝根目录本身的软链接；子目录始终相对已打开的 root fd 操作。
    try:
        os.mkdir(settings.STORAGE_ROOT, mode=0o700)
    except FileExistsError:
        pass
    root_fd = os.open(settings.STORAGE_ROOT, _DIRECTORY_FLAGS)
    try:
        try:
            os.mkdir(_CACHE_DIRECTORY, mode=0o700, dir_fd=root_fd)
        except FileExistsError:
            pass
        directory_fd = os.open(_CACHE_DIRECTORY, _DIRECTORY_FLAGS, dir_fd=root_fd)
    finally:
        os.close(root_fd)
    try:
        metadata = os.fstat(directory_fd)
        if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
            raise OSError(errno.EACCES, "unsafe page preview cache directory")
        return directory_fd
    except BaseException:
        os.close(directory_fd)
        raise


def _open_file(directory_fd: int, name: str, flags: int) -> int:
    file_fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
    try:
        metadata = os.fstat(file_fd)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_nlink != 1
            or metadata.st_uid != os.getuid()
            or metadata.st_mode & 0o077
        ):
            raise OSError(errno.EACCES, "unsafe page preview cache file")
        return file_fd
    except BaseException:
        os.close(file_fd)
        raise


def _discard(directory_fd: int, name: str) -> None:
    # 只删除本命名空间的直接子项，unlink 不跟随软链接，也不递归清理目录。
    if not (_ENTRY_NAME.fullmatch(name) or _TEMP_NAME.fullmatch(name)):
        raise ValueError("invalid page preview cache name")
    try:
        os.unlink(name, dir_fd=directory_fd)
    except FileNotFoundError:
        pass


def _valid_png(preview: bytes, *, max_pixels: int, max_image_bytes: int) -> bool:
    if not 45 <= len(preview) <= max_image_bytes:
        return False
    if (
        not preview.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
        or not preview.endswith(b"\x00\x00\x00\x00IEND\xae\x42\x60\x82")
    ):
        return False
    width, height = struct.unpack(">II", preview[16:24])
    return width > 0 and height > 0 and width * height <= max_pixels


def _read(directory_fd: int, key: str, *, max_pixels: int, max_image_bytes: int) -> bytes | None:
    name = f"{key}.cache"
    try:
        file_fd = _open_file(directory_fd, name, os.O_RDONLY)
        with os.fdopen(file_fd, "rb") as entry:
            metadata = os.fstat(entry.fileno())
            if (
                metadata.st_size > _HEADER_BYTES + max_image_bytes
                or time.time() - metadata.st_mtime > _MAX_IDLE_SECONDS
            ):
                return None
            content = entry.read(_HEADER_BYTES + max_image_bytes + 1)
            header, preview = content[:_HEADER_BYTES], content[_HEADER_BYTES:]
            if (
                len(content) != metadata.st_size
                or header != _MAGIC + bytes.fromhex(key) + hashlib.sha256(preview).digest()
                or not _valid_png(preview, max_pixels=max_pixels, max_image_bytes=max_image_bytes)
            ):
                return None
            # mtime 作为跨进程共享的最近使用时间；触碰失败不影响已校验的预览。
            try:
                os.utime(entry.fileno(), None)
            except OSError:
                logger.debug("Page preview cache access time update skipped")
            return preview
    except FileNotFoundError:
        return None
    except OSError:
        logger.debug("Page preview cache read skipped")
        return None


def _prune(directory_fd: int, *, reserve_bytes: int = 0, reserve_entries: int = 0) -> None:
    """持有维护锁时运行；预留本次写入空间，稳定限制总字节和条目数。"""
    now = time.time()
    entries: list[tuple[float, str, int]] = []
    total_bytes = 0
    with os.scandir(directory_fd) as listing:
        for index, item in enumerate(listing):
            if index >= _MAX_SCAN_ENTRIES:
                # 异常膨胀目录不继续扫描或写入；正常目录最多 4096 条目和 17 个锁。
                raise OSError(errno.EFBIG, "page preview cache directory limit exceeded")
            if _TEMP_NAME.fullmatch(item.name):
                # 所有发布者都持有维护锁；此处只可能是中断后遗留的临时文件。
                _discard(directory_fd, item.name)
                continue
            if not _ENTRY_NAME.fullmatch(item.name):
                continue
            try:
                metadata = item.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(metadata.st_mode) or now - metadata.st_mtime > _MAX_IDLE_SECONDS:
                _discard(directory_fd, item.name)
                continue
            entries.append((metadata.st_mtime, item.name, metadata.st_size))
            total_bytes += metadata.st_size
    count = len(entries)
    for _mtime, name, size in sorted(entries):
        if total_bytes + reserve_bytes <= _MAX_CACHE_BYTES and count + reserve_entries <= _MAX_CACHE_ENTRIES:
            break
        _discard(directory_fd, name)
        total_bytes -= size
        count -= 1


def _maintain(directory_fd: int) -> None:
    """命中时至多每分钟机会维护；锁忙或磁盘不可用均不阻塞返回。"""
    try:
        lock_fd = _open_file(directory_fd, ".maintenance.lock", os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if time.time() - os.fstat(lock_fd).st_mtime >= _MAINTENANCE_INTERVAL:
                _prune(directory_fd)
                os.utime(lock_fd, None)
        finally:
            os.close(lock_fd)
    except OSError:
        logger.debug("Page preview cache maintenance skipped")


def _publish(directory_fd: int, key: str, preview: bytes) -> None:
    if _HEADER_BYTES + len(preview) > _MAX_CACHE_BYTES or _MAX_CACHE_ENTRIES < 1:
        return
    temporary_name = f".tmp-{uuid.uuid4().hex}"
    try:
        lock_fd = _open_file(directory_fd, ".maintenance.lock", os.O_RDWR | os.O_CREAT)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _discard(directory_fd, f"{key}.cache")
            _prune(directory_fd, reserve_bytes=_HEADER_BYTES + len(preview), reserve_entries=1)
            file_fd = _open_file(directory_fd, temporary_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                with os.fdopen(file_fd, "wb") as entry:
                    entry.write(_MAGIC + bytes.fromhex(key) + hashlib.sha256(preview).digest())
                    entry.write(preview)
                    entry.flush()
                    os.fsync(entry.fileno())
                os.replace(temporary_name, f"{key}.cache", src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
                os.fsync(directory_fd)
                os.utime(lock_fd, None)
            finally:
                _discard(directory_fd, temporary_name)
        finally:
            os.close(lock_fd)
    except OSError:
        # PNG 已生成，缓存失败绝不让原来的预览业务失败；也不返回部分缓存内容。
        logger.debug("Page preview cache write skipped")


def cached_page_preview(
    pdf_bytes: bytes,
    page_no: int,
    *,
    dpi: int,
    max_pixels: int,
    max_image_bytes: int,
    render: Callable[[], bytes],
) -> bytes:
    """只复用已验证的成功 PNG；render 的输入/渲染错误原样传播，不负缓存。"""
    if not isinstance(page_no, int) or isinstance(page_no, bool) or page_no < 1:
        raise ValueError("invalid page preview cache page number")
    key = _cache_key(pdf_bytes, page_no, dpi=dpi, max_pixels=max_pixels, max_image_bytes=max_image_bytes)
    try:
        directory_fd = _open_directory()
    except OSError:
        logger.debug("Page preview cache directory unavailable")
        return render()
    try:
        try:
            shard = int(key[:2], 16) % _LOCK_SHARDS
            lock_fd = _open_file(directory_fd, f".render-{shard:02x}.lock", os.O_RDWR | os.O_CREAT)
            try:
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BaseException:
                os.close(lock_fd)
                raise
        except OSError:
            logger.debug("Page preview cache lock unavailable")
            return render()
        try:
            preview = _read(directory_fd, key, max_pixels=max_pixels, max_image_bytes=max_image_bytes)
            if preview is not None:
                _maintain(directory_fd)
                return preview
            preview = render()
            if _valid_png(preview, max_pixels=max_pixels, max_image_bytes=max_image_bytes):
                _publish(directory_fd, key, preview)
            return preview
        finally:
            os.close(lock_fd)
    finally:
        os.close(directory_fd)
