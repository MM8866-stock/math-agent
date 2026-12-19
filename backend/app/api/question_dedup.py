"""正式题自动化查重归并与冲突裁决管理员接口。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, require_admin
from app.database import get_async_session
from app.models.question_dedup import QuestionDedupRun
from app.schemas.question_dedup import (
    DedupCaseListResponse,
    DedupConfigResponse,
    DedupConfigUpdateRequest,
    DedupOverviewResponse,
    DedupRunResponse,
    ResolveDedupCaseRequest,
    StartDedupRunRequest,
)
from app.services.questions.deduplication.service import (
    _serialize_run,
    get_overview,
    list_cases,
    resolve_case,
    start_run,
    update_config,
)
from app.tasks.question_dedup_tasks import run_question_dedup_task
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/question-dedup", tags=["question-dedup"])


@router.get("/overview", response_model=DedupOverviewResponse)
async def get_dedup_overview(
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await db.run_sync(get_overview)


@router.patch("/config", response_model=DedupConfigResponse)
async def patch_dedup_config(
    body: DedupConfigUpdateRequest,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await db.run_sync(lambda sync_db: update_config(sync_db, body))


@router.post("/runs", response_model=DedupRunResponse, status_code=202)
async def create_dedup_run(
    body: StartDedupRunRequest,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    resp = await db.run_sync(
        lambda sync_db: _serialize_run(start_run(sync_db, mode=body.mode, triggered_by=identity.user_id))
    )
    await db.commit()
    run_question_dedup_task.delay(str(resp.id))
    return resp


@router.get("/runs/{run_id}", response_model=DedupRunResponse)
async def get_dedup_run(
    run_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity

    def _load(sync_db):
        run = sync_db.get(QuestionDedupRun, run_id, populate_existing=True)
        if run is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "查重任务记录不存在")
        return _serialize_run(run)

    return await db.run_sync(_load)


@router.get("/cases", response_model=DedupCaseListResponse)
async def get_dedup_cases(
    status: str = Query(default="awaiting_review"),
    conflict_type: str | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await db.run_sync(
        lambda sync_db: list_cases(
            sync_db, status=status, conflict_type=conflict_type, limit=limit, offset=offset
        )
    )


@router.post("/cases/{case_id}/resolve")
async def resolve_dedup_case(
    case_id: uuid.UUID,
    body: ResolveDedupCaseRequest,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    return await db.run_sync(
        lambda sync_db: resolve_case(sync_db, case_id=case_id, body=body, identity=identity)
    )
