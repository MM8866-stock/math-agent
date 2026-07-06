"""题目草稿查询、人工修订、元数据确认和发布接口。"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import get_current_identity
from app.database import get_async_session
from app.schemas.common import PaginatedResponse
from app.schemas.draft import (
    BatchDraftStatusRequest,
    BatchDraftStatusResponse,
    BatchPublishRequest,
    BatchPublishResponse,
    DraftClassifyResponse,
    DraftDetail,
    DraftPatchRequest,
    DraftPatchResponse,
    DraftSourceResponse,
    DraftSummary,
    IngestionIssueResponse,
    MetadataStatusResponse,
    MetadataSuggestionResponse,
    PublishToQuestionRequest,
    PublishRequest,
    PublishResponse,
)
from app.services.drafts.classification import classify_draft_in_thread
from app.services.drafts.editing import (
    batch_mark_content_ready_status,
    delete_draft_record,
    patch_draft_fields,
)
from app.services.drafts.publishing import (
    batch_publish_drafts,
    publish_draft_to_existing_question,
    publish_draft_to_question,
)
from app.services.drafts.metadata import (
    accept_metadata_suggestion_status,
    batch_skip_metadata_status,
    confirm_metadata_status,
    reject_metadata_suggestion_status,
    skip_metadata_status,
)
from app.services.drafts.queries import (
    get_draft_detail,
    get_draft_source_response,
    list_drafts_page,
    list_ingestion_issue_responses,
    list_metadata_suggestion_responses,
)

router = APIRouter(prefix="/question-drafts", tags=["drafts"])


@router.get("", response_model=PaginatedResponse[DraftSummary])
async def list_drafts(
    file_id: uuid.UUID = Query(...),
    review_status: Optional[str] = Query(None),
    min_confidence: Optional[float] = Query(None),
    need_llm_correction: Optional[bool] = Query(None),
    content_status: Optional[str] = Query(None),
    metadata_status: Optional[str] = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """按文件和审核条件分页查询题目草稿。

    参数:
    file_id: 来源文件编号。
    review_status: 可选的人工审核状态筛选。
    min_confidence: 可选的最低切题置信度。
    need_llm_correction: 是否只看需要大模型纠错的草稿。
    content_status: 可选的内容质检状态筛选。
    metadata_status: 可选的元数据确认状态筛选。
    page: 页码，从 1 开始。
    page_size: 每页数量。
    db: 异步数据库会话。

    返回:
    带总数和分页信息的草稿摘要列表。
    """
    return await list_drafts_page(
        db,
        file_id=file_id,
        review_status=review_status,
        min_confidence=min_confidence,
        need_llm_correction=need_llm_correction,
        content_status=content_status,
        metadata_status=metadata_status,
        page=page,
        page_size=page_size,
    )


@router.get("/{draft_id}", response_model=DraftDetail)
async def get_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询单个草稿的完整详情。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    供审核页展示和编辑的草稿详情。

    异常:
    BusinessError: 草稿不存在。
    """
    return await get_draft_detail(db, draft_id)


@router.get("/{draft_id}/source", response_model=DraftSourceResponse)
async def get_draft_source(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询草稿对应的原文件、页面和 OCR 块溯源信息。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    审核页用于定位原文的文件、页面、图片和 OCR 块数据。

    异常:
    BusinessError: 草稿或来源文件不存在。
    """
    return await get_draft_source_response(db, draft_id)


@router.patch("/{draft_id}", response_model=DraftPatchResponse)
async def patch_draft(
    draft_id: uuid.UUID,
    body: DraftPatchRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """用乐观锁更新草稿的人工修订字段。

    参数:
    draft_id: 草稿编号。
    body: 带版本号的草稿修订请求。
    db: 异步数据库会话。

    返回:
    更新后的草稿版本和审核状态。

    异常:
    BusinessError: 草稿不存在或版本号冲突。
    """
    return await patch_draft_fields(db, draft_id=draft_id, body=body)


@router.post(
    "/{draft_id}/classify",
    response_model=DraftClassifyResponse,
    dependencies=[Depends(get_current_identity)],
)
async def classify_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """手动重跑单个草稿的知识点和难度分类。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话，仅用于依赖注入保持接口一致。

    返回:
    最新分类状态、知识点、难度和错误信息。
    """
    return await classify_draft_in_thread(draft_id)


@router.get("/{draft_id}/metadata-suggestions", response_model=list[MetadataSuggestionResponse])
async def list_metadata_suggestions(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询某个草稿的元数据建议历史。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    按创建时间倒序排列的知识点和难度建议列表。
    """
    return await list_metadata_suggestion_responses(db, draft_id)


@router.get("/{draft_id}/ingestion-issues", response_model=list[IngestionIssueResponse])
async def list_ingestion_issues(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询某个草稿在导入过程中发现的质量问题。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    按创建时间倒序排列的问题列表。
    """
    return await list_ingestion_issue_responses(db, draft_id)


@router.post("/{draft_id}/metadata/confirm", response_model=MetadataStatusResponse)
async def confirm_metadata(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """人工确认草稿当前知识点和难度元数据。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿不存在。
    """
    return await confirm_metadata_status(db, draft_id)


@router.post("/{draft_id}/metadata/skip", response_model=MetadataStatusResponse)
async def skip_metadata(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """人工跳过草稿元数据补全。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿不存在。
    """
    return await skip_metadata_status(db, draft_id)


@router.post(
    "/{draft_id}/metadata-suggestions/{suggestion_id}/accept",
    response_model=MetadataStatusResponse,
)
async def accept_metadata_suggestion(
    draft_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """接受一条元数据建议并写回草稿。

    参数:
    draft_id: 草稿编号。
    suggestion_id: 被接受的建议编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿或建议不存在。
    """
    return await accept_metadata_suggestion_status(
        db,
        draft_id=draft_id,
        suggestion_id=suggestion_id,
    )


@router.post(
    "/{draft_id}/metadata-suggestions/{suggestion_id}/reject",
    response_model=MetadataStatusResponse,
)
async def reject_metadata_suggestion(
    draft_id: uuid.UUID,
    suggestion_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """拒绝一条草稿元数据建议。

    参数:
    draft_id: 草稿编号。
    suggestion_id: 被拒绝的建议编号。
    db: 异步数据库会话。

    返回:
    更新后的元数据状态和版本号。

    异常:
    BusinessError: 草稿或建议不存在。
    """
    return await reject_metadata_suggestion_status(
        db,
        draft_id=draft_id,
        suggestion_id=suggestion_id,
    )


@router.post(
    "/{draft_id}/publish",
    response_model=PublishResponse,
    status_code=201,
    dependencies=[Depends(get_current_identity)],
)
async def publish_draft(
    draft_id: uuid.UUID,
    body: PublishRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """把单个草稿发布为正式题目。

    参数:
    draft_id: 草稿编号。
    body: 发布请求，包含学科、学段、年级和发布模式。
    db: 异步数据库会话。

    返回:
    新正式题编号、草稿编号和发布风险提示。

    异常:
    BusinessError: 草稿不存在、不可发布或重复发布。
    """
    return await publish_draft_to_question(db, draft_id=draft_id, body=body)


@router.post(
    "/{draft_id}/publish-to-question",
    response_model=PublishResponse,
    dependencies=[Depends(get_current_identity)],
)
async def publish_draft_to_existing(
    draft_id: uuid.UUID,
    body: PublishToQuestionRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """用当前草稿更新一个已有正式题。"""

    return await publish_draft_to_existing_question(db, draft_id=draft_id, body=body)


@router.post(
    "/batch-publish",
    response_model=BatchPublishResponse,
    dependencies=[Depends(get_current_identity)],
)
async def batch_publish(
    body: BatchPublishRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量发布多个草稿并逐题返回成功/失败结果。

    参数:
    body: 批量发布请求，包含草稿编号列表和发布上下文。
    db: 异步数据库会话。

    返回:
    成功项、失败项和汇总数量；接口始终用普通成功响应承载逐题结果。
    """
    return await batch_publish_drafts(db, body)


@router.post("/batch-metadata/skip", response_model=BatchDraftStatusResponse)
async def batch_skip_metadata(
    body: BatchDraftStatusRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量跳过多个草稿的元数据确认。

    参数:
    body: 批量状态请求，包含草稿编号列表。
    db: 异步数据库会话。

    返回:
    每个草稿的处理结果和汇总数量。
    """
    return await batch_skip_metadata_status(db, body)


@router.post("/batch-content/ready", response_model=BatchDraftStatusResponse)
async def batch_mark_content_ready(
    body: BatchDraftStatusRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量把人工审核后的草稿内容标记为可入库。

    参数:
    body: 批量状态请求，包含草稿编号列表。
    db: 异步数据库会话。

    返回:
    每个草稿的处理结果和汇总数量。
    """
    return await batch_mark_content_ready_status(db, body)


@router.delete(
    "/{draft_id}",
    status_code=204,
    dependencies=[Depends(get_current_identity)],
)
async def delete_draft(
    draft_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """软删除一个题目草稿。

    参数:
    draft_id: 草稿编号。
    db: 异步数据库会话。

    异常:
    BusinessError: 草稿不存在。
    """
    await delete_draft_record(db, draft_id)
