"""试卷库与试卷详情接口。"""

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity, require_admin
from app.database import get_async_session
from app.schemas.papers import PaperPatch
from app.services.papers.editing import assert_version, update_paper
from app.services.imports.deletion import delete_historical_results
from app.services.papers.queries import (
    list_papers,
    paper_audit_events,
    paper_detail,
    paper_or_404,
    paper_questions,
    processing_history,
    serialize_paper,
)

router = APIRouter(prefix="/papers", tags=["papers"])


@router.get("")
async def paper_list(
    q: str | None = None,
    subject: str | None = None,
    grade: str | None = None,
    exam_year: int | None = None,
    region: str | None = None,
    exam_type: str | None = None,
    source: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    result = await list_papers(
        db,
        q=q,
        subject=subject,
        grade=grade,
        exam_year=exam_year,
        region=region,
        exam_type=exam_type,
        source=source,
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
    del identity
    return await paper_detail(db, paper_id)


@router.patch("/{paper_id}")
async def patch_paper(
    paper_id: uuid.UUID,
    body: PaperPatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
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
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await paper_questions(db, paper_id)


@router.get("/{paper_id}/processing-history")
async def get_processing_history(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await processing_history(db, paper_id)


@router.get("/{paper_id}/audit-events")
async def get_paper_audit_events(
    paper_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await paper_audit_events(db, paper_id)


@router.delete("/{paper_id}/historical-results")
async def remove_historical_results(
    paper_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    summary = await delete_historical_results(db, paper_id, actor=identity)
    return summary.to_dict()
