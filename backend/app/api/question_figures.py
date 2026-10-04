"""Authenticated previews for image artifacts referenced by formal questions."""

import hashlib
import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.config import settings
from app.database import get_async_session
from app.models import File, ProcessingArtifact, QuestionFigureReference
from app.services.imports.question_crops import MAX_IMAGE_BYTES
from app.utils.errors import BusinessError, ErrorCode


router = APIRouter(prefix="/questions", tags=["questions"])


def referenced_figure_bytes(artifact, file_record, raw: bytes) -> bytes:
    """已关联到正式题的 question_figure：核来源、原件摘要和 8MiB，不要求候选仍未发布。"""

    if artifact is None or getattr(artifact, "artifact_type", None) != "question_figure":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    metadata = artifact.artifact_metadata if isinstance(getattr(artifact, "artifact_metadata", None), dict) else {}
    digest = hashlib.sha256(raw).hexdigest()
    checksum = getattr(artifact, "checksum", None)
    size = getattr(file_record, "size_bytes", None)
    if (
        metadata.get("derived_from") not in {"confirmed_part_png", "zjw_content_asset"}
        or not isinstance(metadata.get("source_part_id"), str)
        or not metadata.get("source_part_id")
        or not isinstance(metadata.get("bundle_hash"), str)
        or not isinstance(metadata.get("question_key"), str)
        or not isinstance(checksum, str)
        or checksum != getattr(file_record, "sha256", None)
        or digest != checksum
        or type(size) is not int
        or size != len(raw)
        or len(raw) > MAX_IMAGE_BYTES
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question figure verification failed")
    return raw


def _storage_image(file_record):
    if file_record is None or not isinstance(file_record.mime_type, str) or not file_record.mime_type.startswith("image/"):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    storage_root = settings.STORAGE_ROOT.resolve()
    file_path = (storage_root / file_record.storage_key).resolve()
    if not file_path.is_relative_to(storage_root) or not file_path.is_file():
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    return file_path


@router.get("/{question_id}/figures/{artifact_id}")
async def get_question_figure(
    question_id: uuid.UUID,
    artifact_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按题目+artifact 取图片：mineru_image 直接回原图，question_figure 需校验来源与摘要后再返回。"""
    del identity
    reference = await db.scalar(
        select(QuestionFigureReference).where(
            QuestionFigureReference.question_id == question_id,
            QuestionFigureReference.artifact_id == artifact_id,
        )
    )
    if reference is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    artifact = await db.get(ProcessingArtifact, artifact_id)
    file_record = await db.get(File, artifact.file_id) if artifact is not None else None
    if artifact is not None and artifact.artifact_type == "mineru_image":
        file_path = _storage_image(file_record)
        return FileResponse(
            file_path,
            media_type=file_record.mime_type,
            filename=file_record.original_filename,
            content_disposition_type="inline",
        )
    if artifact is None or artifact.artifact_type != "question_figure":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    if file_record is None or type(file_record.size_bytes) is not int or file_record.size_bytes > MAX_IMAGE_BYTES:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question figure verification failed")
    raw = _storage_image(file_record).read_bytes()
    verified = referenced_figure_bytes(artifact, file_record, raw)
    return Response(content=verified, media_type=file_record.mime_type)
