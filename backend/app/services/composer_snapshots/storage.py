"""Verified local image copies, accessed through a trusted directory descriptor."""

from __future__ import annotations

import hashlib
import os
import re
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Iterator
from uuid import uuid4

import fitz

from app.services.composer_snapshots.types import CopiedImage
from app.utils.errors import BusinessError, ErrorCode
from app.utils.file_descriptors import read_fd_bytes

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_PAPER_IMAGE_BYTES = 128 * 1024 * 1024
_SHA256 = re.compile(r"[0-9a-f]{64}")
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_IMAGE_SUFFIXES = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/tiff": "tif",
}


def _invalid_image() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "题图校验失败，无法生成完整快照")


def _image_mime(raw: bytes) -> str | None:
    """Recognize bitmap containers, never PDF, XML/SVG or a declared MIME alone."""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"BM"):
        return "image/bmp"
    if raw.startswith((b"II\x2a\x00", b"MM\x00\x2a")):
        return "image/tiff"
    return None


def validate_image(*, raw: bytes, expected_sha256: str, expected_size: int, mime_type: str) -> None:
    """Validate the exact source bytes before creating any filesystem objects."""
    if (
        type(raw) is not bytes
        or type(expected_size) is not int
        or expected_size < 0
        or expected_size != len(raw)
        or not isinstance(expected_sha256, str)
        or _SHA256.fullmatch(expected_sha256) is None
        or hashlib.sha256(raw).hexdigest() != expected_sha256
    ):
        raise _invalid_image()
    if len(raw) > MAX_IMAGE_BYTES:
        raise BusinessError(ErrorCode.FILE_TOO_LARGE, "单张题图超过8 MiB上限")
    if mime_type not in _IMAGE_SUFFIXES or _image_mime(raw) != mime_type:
        raise BusinessError(ErrorCode.MIME_MISMATCH, "题图格式与声明不一致")
    try:
        # image_profile() has a broken SWIG bytes binding in the locked release.
        # Pixmap actually decodes the bitmap instead of trusting the magic bytes.
        pixmap = fitz.Pixmap(raw)
        if pixmap.width <= 0 or pixmap.height <= 0 or pixmap.n <= 0:
            raise ValueError("empty bitmap")
    except Exception as exc:
        raise BusinessError(ErrorCode.INVALID_FILE, "题图无法解码") from exc


def check_paper_image_budget(total_bytes: int) -> None:
    """Called by the composer on the sum of every copied figure in the paper."""
    if type(total_bytes) is not int or total_bytes < 0:
        raise _invalid_image()
    if total_bytes > MAX_PAPER_IMAGE_BYTES:
        raise BusinessError(ErrorCode.FILE_TOO_LARGE, "试卷题图合计超过128 MiB上限")


@contextmanager
def _directory_fd(storage_root: Path, *, create: bool = False) -> Iterator[int]:
    """The configured root is trusted; every descendant is opened without symlinks."""
    if create:
        storage_root.mkdir(parents=True, exist_ok=True)
    root = storage_root.resolve(strict=True)
    descriptor = os.open(root, _DIRECTORY_FLAGS)
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def read_storage_bytes(*, storage_root: Path, storage_key: str, max_bytes: int = MAX_IMAGE_BYTES) -> bytes:
    """Only relative regular files; no traversal, symlink component or unbounded read."""
    if not isinstance(storage_key, str) or not storage_key or "\\" in storage_key:
        raise _invalid_image()
    key = PurePosixPath(storage_key)
    parts = storage_key.split("/")
    if key.is_absolute() or any(part in {"", ".", ".."} for part in parts):
        raise _invalid_image()
    try:
        with _directory_fd(storage_root) as root_fd:
            parent_fd = os.dup(root_fd)
            try:
                for part in parts[:-1]:
                    next_fd = os.open(part, _DIRECTORY_FLAGS, dir_fd=parent_fd)
                    os.close(parent_fd)
                    parent_fd = next_fd
                file_fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent_fd)
                try:
                    return read_fd_bytes(file_fd, max_bytes=max_bytes)
                finally:
                    os.close(file_fd)
            finally:
                os.close(parent_fd)
    except (OSError, ValueError, TypeError) as exc:
        raise _invalid_image() from exc


def copy_verified_image(
    *, raw: bytes, expected_sha256: str, expected_size: int, mime_type: str,
    storage_root: Path,
) -> CopiedImage:
    """Write and sync a complete temp file, then atomically create its private name."""
    validate_image(raw=raw, expected_sha256=expected_sha256, expected_size=expected_size, mime_type=mime_type)
    resource_id = uuid4()
    filename = f"{resource_id.hex}.{_IMAGE_SUFFIXES[mime_type]}"
    temporary = f".{resource_id.hex}.tmp"
    temporary_exists = final_exists = False
    try:
        with _directory_fd(storage_root, create=True) as root_fd:
            try:
                os.mkdir("composer", mode=0o700, dir_fd=root_fd)
            except FileExistsError:
                pass
            directory_fd = os.open("composer", _DIRECTORY_FLAGS, dir_fd=root_fd)
            try:
                file_fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory_fd)
                temporary_exists = True
                with os.fdopen(file_fd, "wb") as stream:
                    if stream.write(raw) != len(raw):
                        raise OSError("incomplete image write")
                    stream.flush()
                    os.fsync(stream.fileno())
                # link is atomic and cannot replace an existing name, unlike replace().
                os.link(temporary, filename, src_dir_fd=directory_fd, dst_dir_fd=directory_fd, follow_symlinks=False)
                final_exists = True
                os.unlink(temporary, dir_fd=directory_fd)
                temporary_exists = False
                os.fsync(directory_fd)
            except BaseException:
                # Both names are server-generated basenames inside this opened namespace.
                for name, created in ((temporary, temporary_exists), (filename, final_exists)):
                    if created:
                        try:
                            os.unlink(name, dir_fd=directory_fd)
                        except OSError:
                            pass  # Unreferenced orphan, eligible for the bounded GC.
                raise
            finally:
                os.close(directory_fd)
    except (OSError, ValueError, TypeError) as exc:
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "题图快照写入失败") from exc
    return CopiedImage(
        id=resource_id, mime_type=mime_type, size_bytes=len(raw), sha256=expected_sha256,
        storage_key=f"composer/{filename}",
    )
