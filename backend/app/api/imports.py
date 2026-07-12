"""共享题库导入提交接口。"""

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.database import get_async_session
from app.schemas.imports import FileImportResponse
from app.services.imports.submission import LocalPdfMetadata, submit_local_pdf
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/imports", tags=["imports"])


@router.post("/file", response_model=FileImportResponse)
async def import_local_pdf(
    response: Response,
    file: UploadFile = File(...),
    paper_title: str | None = Form(None, max_length=512),
    subject: str = Form("math", max_length=64),
    stage: str | None = Form(None, max_length=64),
    grade: str | None = Form(None, max_length=64),
    semester: str | None = Form(None, max_length=64),
    exam_year: int | None = Form(None, ge=0, le=9999),
    region: str | None = Form(None, max_length=128),
    exam_type: str | None = Form(None, max_length=128),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> FileImportResponse:
    """普通登录用户提交本地 PDF，不启动后续 Celery 管线。"""

    try:
        result = await submit_local_pdf(
            db,
            file=file,
            metadata=LocalPdfMetadata(
                paper_title=paper_title,
                subject=subject,
                stage=stage,
                grade=grade,
                semester=semester,
                exam_year=exam_year,
                region=region,
                exam_type=exam_type,
            ),
            identity=identity,
        )
    except BusinessError:
        raise
    except Exception as exc:
        await db.rollback()
        raise BusinessError(
            ErrorCode.INTERNAL_ERROR,
            "File import could not be created",
        ) from exc
    response.status_code = 200 if result.duplicate else 202
    return result
