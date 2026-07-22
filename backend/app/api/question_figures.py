"""Authenticated previews for image artifacts referenced by formal questions."""

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.config import settings
from app.database import get_async_session
from app.models import File, ProcessingArtifact, Question
from app.utils.errors import BusinessError, ErrorCode


router = APIRouter(prefix="/questions", tags=["questions"])


@router.get("/{question_id}/figures/{artifact_id}", response_class=FileResponse)
async def get_question_figure(
    question_id: uuid.UUID,
    artifact_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    question = await db.get(Question, question_id)
    if question is None or not _references_artifact(question.figures, artifact_id):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    artifact = await db.get(ProcessingArtifact, artifact_id)
    if artifact is None or artifact.artifact_type != "mineru_image":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    file_record = await db.get(File, artifact.file_id)
    if file_record is None or not file_record.mime_type.startswith("image/"):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    storage_root = settings.STORAGE_ROOT.resolve()
    file_path = (storage_root / file_record.storage_key).resolve()
    if not file_path.is_relative_to(storage_root) or not file_path.is_file():
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question figure not found")
    return FileResponse(
        file_path,
        media_type=file_record.mime_type,
        filename=file_record.original_filename,
        content_disposition_type="inline",
    )


def _references_artifact(figures: object, artifact_id: uuid.UUID) -> bool:
    if not isinstance(figures, list):
        return False
    expected = str(artifact_id)
    return any(
        isinstance(figure, dict) and figure.get("artifact_id") == expected
        for figure in figures
    )
