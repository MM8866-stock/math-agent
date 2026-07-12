"""不可变导入文件的安全落盘与清理。"""

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import UploadFile

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import sanitize_filename

UPLOAD_CHUNK_SIZE = 1024 * 1024
PDF_MIME_TYPE = "application/pdf"


@dataclass(frozen=True)
class StoredUpload:
    """一次已校验、尚未写入数据库的不可变上传。"""

    storage_key: str
    path: Path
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


def _storage_path(storage_key: str) -> Path:
    root = settings.STORAGE_ROOT.resolve()
    candidate = (root / storage_key).resolve()
    if candidate == root or root not in candidate.parents:
        raise ValueError("storage key escapes configured storage root")
    return candidate


def remove_stored_upload(upload: StoredUpload) -> None:
    """仅删除配置存储根目录内的未引用上传。"""

    try:
        path = _storage_path(upload.storage_key)
    except ValueError:
        return
    if path.exists() and path.is_file():
        path.unlink()
    parent = path.parent
    root = settings.STORAGE_ROOT.resolve()
    if parent != root and parent.exists() and not any(parent.iterdir()):
        parent.rmdir()


async def save_pdf_upload(file: UploadFile) -> StoredUpload:
    """流式校验并以随机键不可覆盖地保存 PDF。"""

    original_filename = sanitize_filename(file.filename or "unnamed")
    _validate_pdf_name_and_mime(file, original_filename)

    storage_key = f"imports/{uuid.uuid4()}.pdf"
    destination = _storage_path(storage_key)
    destination.parent.mkdir(parents=True, exist_ok=True)
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    total_size = 0
    header = bytearray()
    digest = hashlib.sha256()

    try:
        with destination.open("xb") as output:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > max_bytes:
                    raise BusinessError(
                        ErrorCode.FILE_TOO_LARGE,
                        f"File exceeds {settings.MAX_FILE_SIZE_MB}MB limit",
                    )
                if len(header) < 8:
                    header.extend(chunk[: 8 - len(header)])
                digest.update(chunk)
                output.write(chunk)
        if not bytes(header).startswith(b"%PDF"):
            raise BusinessError(
                ErrorCode.MIME_MISMATCH,
                "File content is not a PDF",
            )
    except Exception:
        partial = StoredUpload(
            storage_key=storage_key,
            path=destination,
            original_filename=original_filename,
            mime_type=PDF_MIME_TYPE,
            size_bytes=total_size,
            sha256=digest.hexdigest(),
        )
        remove_stored_upload(partial)
        raise

    return StoredUpload(
        storage_key=storage_key,
        path=destination,
        original_filename=original_filename,
        mime_type=PDF_MIME_TYPE,
        size_bytes=total_size,
        sha256=digest.hexdigest(),
    )
