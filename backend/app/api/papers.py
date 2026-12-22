"""试卷库与试卷详情接口。"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity, require_admin
from app.config import settings
from app.database import get_async_session
from app.models import File
from app.schemas.papers import PaperBatchDelete, PaperPatch
from app.services.papers.editing import assert_version, update_paper
from app.services.imports.deletion import delete_historical_results, delete_papers
from app.services.papers.pilot import attach_pilot_solutions
from app.services.papers.queries import (
    list_papers,
    paper_audit_events,
    paper_detail,
    paper_or_404,
    paper_questions,
    processing_history,
    serialize_paper,
)
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/papers", tags=["papers"])


@router.get("")
async def paper_list(
    q: str | None = None,
    subject: str | None = None,
    grade: str | None = None,
    semester: str | None = None,
    exam_year: int | None = None,
    exam_year_max: int | None = None,
    region: str | None = None,
    school: str | None = Query(None, max_length=128),
    exam_type: str | None = None,
    source: str | None = None,
    created_from: AwareDatetime | None = Query(None),
    created_to: AwareDatetime | None = Query(None),
    sort_by: Literal["name", "created_at"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按元数据与入库时间筛选，按名称或入库时间排序分页返回试卷列表。"""
    del identity
    result = await list_papers(
        db,
        q=q,
        subject=subject,
        grade=grade,
        semester=semester,
        exam_year=exam_year,
        exam_year_max=exam_year_max,
        region=region,
        school=school,
        exam_type=exam_type,
        source=source,
        created_from=created_from,
        created_to=created_to,
        sort_by=sort_by,
        sort_order=sort_order,
        page=page,
        page_size=page_size,
    )
    return {**result, "page": page, "page_size": page_size}


@router.get("/{paper_id}")
async def get_paper(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回单张试卷详情（含题目数等汇总字段）。"""
    del identity
    return await paper_detail(db, paper_id)


@router.get("/{paper_id}/standard-pdf", response_class=FileResponse)
async def get_paper_standard_pdf(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """以内联方式返回试卷标准 PDF；文件记录缺失或路径越界都按未找到处理。"""
    del identity
    paper = await paper_or_404(db, paper_id)
    if paper.standard_file_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper standard PDF not found")
    file_record = await db.get(File, paper.standard_file_id)
    if file_record is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper standard PDF not found")
    storage_root = settings.STORAGE_ROOT.resolve()
    file_path = (storage_root / file_record.storage_key).resolve()
    if not file_path.is_relative_to(storage_root) or not file_path.is_file():
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper standard PDF not found")
    return FileResponse(
        file_path,
        media_type="application/pdf",
        filename=file_record.original_filename,
        content_disposition_type="inline",
    )


@router.patch("/{paper_id}")
async def patch_paper(
    paper_id: uuid.UUID,
    body: PaperPatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按乐观锁 version 更新试卷元数据，并返回更新后的详情。"""
    paper = await paper_or_404(db, paper_id, for_update=True)
    assert_version(paper, body.version)
    await update_paper(
        db,
        paper=paper,
        values=body.model_dump(exclude={"version"}, exclude_unset=True),
        identity=identity,
    )
    await db.commit()
    question_count = len((await paper_questions(db, paper.id))["items"])
    return serialize_paper(paper, detail=True, question_count=question_count)


@router.get("/{paper_id}/questions")
async def get_paper_questions(
    paper_id: uuid.UUID,
    request: Request,
    response: Response,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回该试卷下的题目列表。"""
    result = await paper_questions(db, paper_id)
    response.headers["Cache-Control"] = "private, no-store"
    await attach_pilot_solutions(
        db, paper_id, result["items"], identity, request.client.host if request.client else None,
    )
    return result


@router.get("/{paper_id}/processing-history")
async def get_processing_history(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回该试卷的导入与重处理历史。"""
    del identity
    return await processing_history(db, paper_id)


@router.get("/{paper_id}/audit-events")
async def get_paper_audit_events(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回该试卷的审计事件列表。"""
    del identity
    return await paper_audit_events(db, paper_id)


@router.delete("/{paper_id}/historical-results")
async def remove_historical_results(
    paper_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    """管理员删除该试卷的历史结果，返回删除汇总。"""
    summary = await delete_historical_results(db, paper_id, actor=identity)
    return summary.to_dict()


@router.post("/batch-delete")
async def batch_delete_papers(
    body: PaperBatchDelete,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    """删除所选试卷：逐张独立提交，并返回每张的结果与失败原因。"""

    results = await delete_papers(db, body.paper_ids, actor=identity)
    deleted_count = sum(1 for item in results if item["status"] == "deleted")
    return {
        "deleted_count": deleted_count,
        "failed_count": len(results) - deleted_count,
        "results": results,
    }
