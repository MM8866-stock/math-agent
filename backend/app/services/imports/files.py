"""不可变导入文件的安全落盘、验证、提升与清理。"""

import hashlib
import os
import stat
import uuid
from dataclasses import dataclass
from pathlib import Path

import anyio
import fitz
from fastapi import UploadFile

from app.config import settings
from app.services.imports.pdf_admission import PdfUploadLimits, pdf_upload_limits, validate_pdf_admission
from app.utils.errors import BusinessError, ErrorCode
from app.utils.file_descriptors import verified_fd_path
from app.utils.security import sanitize_filename

UPLOAD_CHUNK_SIZE = 1024 * 1024
PDF_MIME_TYPE = "application/pdf"
_TRAILING_WHITESPACE = b" \t\r\n\f\v"
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW


@dataclass(frozen=True)
class StoredUpload:
    """一次已校验、尚未提升为最终资产的 staging 上传。"""

    storage_key: str
    staging_name: str
    final_name: str
    original_filename: str
    mime_type: str
    size_bytes: int
    sha256: str


def _validate_pdf_name_and_mime(file: UploadFile, original_filename: str) -> None:
    if Path(original_filename).suffix.lower() != ".pdf":
        raise BusinessError(
            ErrorCode.UNSUPPORTED_FORMAT,
            "Only PDF files are supported",
        )
    if file.content_type != PDF_MIME_TYPE:
        raise BusinessError(
            ErrorCode.MIME_MISMATCH,
            "Declared MIME type must be application/pdf",
        )


def _open_uploads_directory(*, create: bool) -> int:
    root = settings.STORAGE_ROOT
    try:
        root_stat = os.lstat(root)
    except FileNotFoundError:
        if not create:
            raise
        try:
            os.mkdir(root, mode=0o700)
        except FileExistsError:
            pass
        root_stat = os.lstat(root)
    if stat.S_ISLNK(root_stat.st_mode) or not stat.S_ISDIR(root_stat.st_mode):
        raise OSError("unsafe storage root")

    root_fd = os.open(root, _DIRECTORY_FLAGS)
    try:
        if create:
            try:
                os.mkdir("uploads", mode=0o700, dir_fd=root_fd)
            except FileExistsError:
                pass
        return os.open("uploads", _DIRECTORY_FLAGS, dir_fd=root_fd)
    finally:
        os.close(root_fd)


def _open_staging_file(staging_name: str) -> int:
    uploads_fd = _open_uploads_directory(create=True)
    try:
        return os.open(
            staging_name,
            _FILE_FLAGS,
            0o600,
            dir_fd=uploads_fd,
        )
    finally:
        os.close(uploads_fd)


def _write_chunk(file_fd: int, chunk: bytes) -> None:
    view = memoryview(chunk)
    while view:
        written = os.write(file_fd, view)
        if written <= 0:
            raise OSError("short upload write")
        view = view[written:]


def _open_staging_read(staging_name: str) -> int:
    uploads_fd = _open_uploads_directory(create=False)
    try:
        return os.open(
            staging_name,
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=uploads_fd,
        )
    finally:
        os.close(uploads_fd)


def _sync_and_close(file_fd: int) -> None:
    try:
        os.fsync(file_fd)
    finally:
        os.close(file_fd)


def _close_file(file_fd: int) -> None:
    os.close(file_fd)


def _validate_pdf_document(file_fd: int, limits: PdfUploadLimits | None = None) -> None:
    try:
        with verified_fd_path(file_fd) as descriptor_path:
            size = os.lseek(file_fd, 0, os.SEEK_END)
            os.lseek(file_fd, max(0, size - 4096), os.SEEK_SET)
            tail = os.read(file_fd, min(size, 4096))
            if not tail.rstrip(_TRAILING_WHITESPACE).endswith(b"%%EOF"):
                raise ValueError("invalid PDF trailer")
            with fitz.open(descriptor_path) as document:
                if (
                    not document.is_pdf
                    or document.is_repaired
                    or document.page_count < 1
                    or document.xref_length() < 2
                ):
                    raise ValueError("invalid PDF structure")
                if not document.pdf_trailer():
                    raise ValueError("missing PDF trailer dictionary")
                validate_pdf_admission(document, limits or pdf_upload_limits())
                for page_number in range(document.page_count):
                    page = document.load_page(page_number)
                    if page.xref < 1 or not document.xref_object(page.xref):
                        raise ValueError("invalid PDF page xref")
    except BusinessError:
        raise
    except Exception as exc:
        raise BusinessError(
            ErrorCode.INVALID_FILE,
            "Uploaded file is not a valid PDF",
        ) from exc


def _unlink_upload_names(names: tuple[str, ...]) -> None:
    try:
        uploads_fd = _open_uploads_directory(create=False)
    except FileNotFoundError:
        return
    try:
        for name in names:
            try:
                os.unlink(name, dir_fd=uploads_fd)
            except FileNotFoundError:
                pass
        os.fsync(uploads_fd)
    finally:
        os.close(uploads_fd)
    root = settings.STORAGE_ROOT
    try:
        root_fd = os.open(root, _DIRECTORY_FLAGS)
    except FileNotFoundError:
        return
    try:
        try:
            os.rmdir("uploads", dir_fd=root_fd)
        except OSError:
            return
    finally:
        os.close(root_fd)
    try:
        os.rmdir(root)
    except OSError:
        pass


async def remove_stored_upload(upload: StoredUpload) -> None:
    """仅通过安全目录句柄删除本次 staging 或最终文件。"""

    await anyio.to_thread.run_sync(
        _unlink_upload_names,
        (upload.staging_name, upload.final_name),
    )


def _promote_staging_file(staging_name: str, final_name: str) -> None:
    uploads_fd = _open_uploads_directory(create=False)
    try:
        os.link(
            staging_name,
            final_name,
            src_dir_fd=uploads_fd,
            dst_dir_fd=uploads_fd,
            follow_symlinks=False,
        )
        os.unlink(staging_name, dir_fd=uploads_fd)
        os.fsync(uploads_fd)
    finally:
        os.close(uploads_fd)


async def promote_stored_upload(upload: StoredUpload) -> None:
    """无覆盖地把 staging 文件原子发布为最终不可变资产。"""

    await anyio.to_thread.run_sync(
        _promote_staging_file,
        upload.staging_name,
        upload.final_name,
    )


async def save_pdf_upload(file: UploadFile) -> StoredUpload:
    """流式写入安全 staging 文件并验证真实 PDF 结构。"""

    original_filename = sanitize_filename(file.filename or "unnamed")
    _validate_pdf_name_and_mime(file, original_filename)
    upload_id = str(uuid.uuid4())
    staging_name = f".{upload_id}.staging"
    final_name = f"{upload_id}.pdf"
    storage_key = f"uploads/{final_name}"
    limits = pdf_upload_limits()
    max_bytes = limits.max_file_bytes
    total_size = 0
    header = bytearray()
    digest = hashlib.sha256()
    file_fd = await anyio.to_thread.run_sync(_open_staging_file, staging_name)
    upload = StoredUpload(
        storage_key=storage_key,
        staging_name=staging_name,
        final_name=final_name,
        original_filename=original_filename,
        mime_type=PDF_MIME_TYPE,
        size_bytes=0,
        sha256="",
    )

    try:
        while True:
            chunk = await file.read(UPLOAD_CHUNK_SIZE)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > max_bytes:
                raise BusinessError(
                    ErrorCode.FILE_TOO_LARGE,
                    f"PDF 为 {total_size / (1024 * 1024):.1f} MiB，超过当前导入上限 "
                    f"{max_bytes / (1024 * 1024):g} MiB；尚未创建导入任务",
                )
            if len(header) < 8:
                header.extend(chunk[: 8 - len(header)])
            digest.update(chunk)
            await anyio.to_thread.run_sync(_write_chunk, file_fd, chunk)
        if not bytes(header).startswith(b"%PDF"):
            raise BusinessError(
                ErrorCode.INVALID_FILE,
                "Uploaded file is not a valid PDF",
            )
        await anyio.to_thread.run_sync(_sync_and_close, file_fd)
        file_fd = -1
        read_fd = await anyio.to_thread.run_sync(_open_staging_read, staging_name)
        try:
            await anyio.to_thread.run_sync(_validate_pdf_document, read_fd, limits)
        finally:
            await anyio.to_thread.run_sync(_close_file, read_fd)
    except Exception:
        if file_fd >= 0:
            await anyio.to_thread.run_sync(_close_file, file_fd)
        await remove_stored_upload(upload)
        raise

    return StoredUpload(
        storage_key=storage_key,
        staging_name=staging_name,
        final_name=final_name,
        original_filename=original_filename,
        mime_type=PDF_MIME_TYPE,
        size_bytes=total_size,
        sha256=digest.hexdigest(),
    )
