"""Authenticated textbook catalogue and administrator-only classification batches."""

import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from fastapi import APIRouter, Depends

from app.api.dependencies import Identity, get_current_identity, require_admin
from app.database import get_async_session
from app.schemas.textbook_jobs import BatchPause, BatchSelection, BatchStart
from app.services.textbooks import jobs
from app.services.textbooks.catalog import load_catalog

router = APIRouter(prefix="/textbooks", tags=["textbooks"])


@router.get("/sh-hs-math")
async def get_sh_hs_math_catalog(identity: Identity = Depends(get_current_identity)):
    del identity
    catalog = load_catalog()
    return {
        "catalog_version": catalog.catalog_version,
        "nodes": [node.model_dump(exclude={"pdf_page"}) for node in catalog.nodes],
    }


@router.post("/sh-hs-math/batches/preview")
async def preview_classification_batch(
    body: BatchSelection,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await jobs.preview(db, body.question_ids)


@router.post("/sh-hs-math/batches", status_code=202)
async def start_classification_batch(
    body: BatchStart,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    batch, reused = await jobs.start(db, body.question_ids, key=body.idempotency_key, actor_id=identity.user_id)
    response = await jobs.status(db, batch)
    await db.commit()
    return {**response, "reused": reused}


@router.get("/sh-hs-math/batches/{batch_id}")
async def get_classification_batch(
    batch_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    return await jobs.status(db, await jobs.get_batch(db, batch_id))


@router.put("/sh-hs-math/batches/{batch_id}/pause")
async def set_classification_batch_pause(
    batch_id: uuid.UUID,
    body: BatchPause,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    response = await jobs.set_paused(db, batch_id, body.paused)
    await db.commit()
    return response


@router.post("/sh-hs-math/batches/{batch_id}/retry-unsent")
async def retry_unsent_classification(
    batch_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    response = await jobs.retry_unsent(db, batch_id)
    await db.commit()
    return response
