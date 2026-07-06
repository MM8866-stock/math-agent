"""组卷网导入、批次查询、来源预览和重试接口。"""

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.database import get_async_session
from app.models.zjw_source_question import ZjwSourceQuestion
from app.schemas.zjw import (
    ZjwBatchDetailResponse,
    ZjwBrowserPayloadImportRequest,
    ZjwImportAcceptedResponse,
    ZjwPaperDetailResponse,
    ZjwPaperRetryRequest,
    ZjwQuestionRetryRequest,
    ZjwRetryResponse,
    ZjwSourceQuestionDetailResponse,
    ZjwUrlImportRequest,
)
from app.services.zjw.import_orchestrator import (
    ZjwImportOrchestrator,
    get_zjw_batch_detail,
    get_zjw_paper_detail,
    get_zjw_source_question_detail,
    preview_png_path_for_question,
)
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/zjw", tags=["zjw"])


def get_zjw_import_orchestrator() -> ZjwImportOrchestrator:
    """构造默认 ZJW 导入编排服务。"""

    return ZjwImportOrchestrator()


@router.post("/imports/urls", response_model=ZjwImportAcceptedResponse, status_code=202)
async def import_zjw_urls(
    body: ZjwUrlImportRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    orchestrator: ZjwImportOrchestrator = Depends(get_zjw_import_orchestrator),
):
    """提交单个或批量组卷网 URL 导入。"""

    return await orchestrator.submit_url_import(
        db,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        request=body,
    )


@router.post("/imports/browser-payload", response_model=ZjwImportAcceptedResponse, status_code=202)
async def import_zjw_browser_payload(
    body: ZjwBrowserPayloadImportRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    orchestrator: ZjwImportOrchestrator = Depends(get_zjw_import_orchestrator),
):
    """提交浏览器侧结构化 payload，并进入同一来源链路。"""

    return await orchestrator.submit_browser_payload(
        db,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        request=body,
    )


@router.get("/imports/{batch_id}", response_model=ZjwBatchDetailResponse)
async def get_zjw_import_batch(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """查询 ZJW 导入批次详情。"""

    return await get_zjw_batch_detail(db, tenant_id=identity.tenant_id, batch_id=batch_id)


@router.get("/papers/{paper_id}", response_model=ZjwPaperDetailResponse)
async def get_zjw_paper(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """查询来源试卷详情、render、split 和当前题目。"""

    return await get_zjw_paper_detail(db, tenant_id=identity.tenant_id, paper_id=paper_id)


@router.post("/papers/{paper_id}/retry", response_model=ZjwRetryResponse, status_code=202)
async def retry_zjw_paper(
    paper_id: uuid.UUID,
    body: ZjwPaperRetryRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    orchestrator: ZjwImportOrchestrator = Depends(get_zjw_import_orchestrator),
):
    """按来源试卷粒度重试 collect/render/mineru/split。"""

    return await orchestrator.retry_paper(
        db,
        tenant_id=identity.tenant_id,
        paper_id=paper_id,
        request=body,
    )


@router.get("/questions/{source_question_id}", response_model=ZjwSourceQuestionDetailResponse)
async def get_zjw_question(
    source_question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """查询来源题详情、预览、元数据和切题证据。"""

    return await get_zjw_source_question_detail(
        db,
        tenant_id=identity.tenant_id,
        source_question_id=source_question_id,
    )


@router.post("/questions/{source_question_id}/retry", response_model=ZjwRetryResponse, status_code=202)
async def retry_zjw_question(
    source_question_id: uuid.UUID,
    body: ZjwQuestionRetryRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    orchestrator: ZjwImportOrchestrator = Depends(get_zjw_import_orchestrator),
):
    """按来源题粒度重试 split_match/draft/classify。"""

    return await orchestrator.retry_question(
        db,
        tenant_id=identity.tenant_id,
        source_question_id=source_question_id,
        request=body,
    )


@router.get("/assets/questions/{source_question_id}/preview.png")
async def get_zjw_question_preview_png(
    source_question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """受控读取来源题 PNG 预览。"""

    source_question = await db.get(ZjwSourceQuestion, source_question_id)
    if source_question is None or source_question.tenant_id != identity.tenant_id:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question preview not found")
    return FileResponse(preview_png_path_for_question(source_question))
