"""文件上传保存、存储路径解析和导入产物清理。"""

import shutil
import uuid
from pathlib import Path

from fastapi import UploadFile
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.file import File as FileModel
from app.models.llm_call_log import LlmCallLog
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.question_draft import QuestionDraft
from app.models.question_ingestion_issue import QuestionIngestionIssue
from app.models.question_metadata_suggestion import QuestionMetadataSuggestion
from app.services.content_hash import sha256_file
from app.services.files.constants import UPLOAD_CHUNK_SIZE, UPLOAD_HEADER_BYTES
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import validate_file_extension, validate_file_metadata


def safe_remove_path(path: Path) -> None:
    """安全删除存储根目录内的文件或目录。

    参数:
        path: 待删除路径，可以是文件或目录。

    说明:
        只有解析后仍位于存储根目录内的路径才会被删除。
    """

    storage_root = settings.STORAGE_ROOT.resolve()
    try:
        resolved = path.resolve()
    except FileNotFoundError:
        return
    if resolved != storage_root and storage_root not in resolved.parents:
        return
    if resolved.is_dir():
        shutil.rmtree(resolved, ignore_errors=True)
    elif resolved.exists():
        resolved.unlink()


def resolve_storage_path(raw_path: str) -> Path:
    """把数据库中的存储路径还原为本机路径。

    参数:
        raw_path: 文件表中保存的绝对路径或相对存储路径。

    返回:
        可用于读写和删除的 Path 对象。
    """

    path = Path(raw_path)
    if path.is_absolute():
        return path
    storage_root_name = settings.STORAGE_ROOT.name
    if path.parts and path.parts[0] == storage_root_name:
        return path
    return settings.STORAGE_ROOT / path


async def cleanup_file_artifacts(db: AsyncSession, file_rec: FileModel) -> None:
    """清理某个导入文件产生的临时产物。

    参数:
        db: 异步数据库会话。
        file_rec: 要取消或清理的文件记录。

    说明:
        只清理 OCR、草稿、导入问题、元数据建议、LLM 日志和存储文件，不删除正式题库数据。
    """

    # 取消导入时需要清理“未入正式题库”的中间产物，避免下次重试读到旧草稿/OCR 块。
    # LLM 调用日志也按文件清掉；正式题库本身不在这里删除。
    draft_ids = select(QuestionDraft.id).where(QuestionDraft.file_id == file_rec.id)
    await db.execute(
        delete(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id.in_(draft_ids)
        )
    )
    await db.execute(
        delete(QuestionIngestionIssue).where(QuestionIngestionIssue.file_id == file_rec.id)
    )
    await db.execute(delete(QuestionDraft).where(QuestionDraft.file_id == file_rec.id))
    await db.execute(delete(OcrBlock).where(OcrBlock.file_id == file_rec.id))
    await db.execute(delete(ParsedPage).where(ParsedPage.file_id == file_rec.id))

    # 取消导入后清掉该文件的 LLM 使用记录，避免后续重试混入旧阶段日志。
    await db.execute(delete(LlmCallLog).where(LlmCallLog.file_id == file_rec.id))

    storage_path = resolve_storage_path(file_rec.storage_path)
    safe_remove_path(storage_path)
    safe_remove_path(settings.STORAGE_ROOT / str(file_rec.id))


async def save_upload_stream(file: UploadFile, original_name: str) -> tuple[Path, str, str]:
    """把上传文件流式保存到本地存储并计算内容哈希。

    参数:
        file: FastAPI 上传文件对象。
        original_name: 清洗后的原始文件名。

    返回:
        保存路径、校验后的扩展名和文件 SHA256 哈希。

    异常:
        BusinessError: 文件过大、扩展名不支持或文件头校验失败。
    """

    # 上传文件可能很大，必须边读边写、边累计大小；不能一次性读入内存。
    # header 只保留前几个字节，用于后续 magic bytes 校验。
    ext = validate_file_extension(original_name)
    dest_dir = settings.STORAGE_ROOT / "uploads"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"{uuid.uuid4()}{ext}"
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    total_size = 0
    header = bytearray()

    try:
        with dest_path.open("wb") as dest:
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
                if len(header) < UPLOAD_HEADER_BYTES:
                    header.extend(chunk[: UPLOAD_HEADER_BYTES - len(header)])
                dest.write(chunk)
        ext = validate_file_metadata(total_size, original_name, bytes(header))
    except Exception:
        safe_remove_path(dest_path)
        raise
    return dest_path, ext, sha256_file(dest_path)
