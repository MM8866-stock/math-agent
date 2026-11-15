"""Private development-reference HTTP assembly with verified identities."""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.config import settings
from app.schemas.difficulty_reference import (
    CreateReferenceInput,
    CreateReferenceResult,
    LabelInput,
    LabelResult,
    ReferenceList,
    ReferenceView,
)
from app.services.difficulty_calibration.review import save_reference_label
from app.services.difficulty_calibration.session import get_reference_session
from app.services.difficulty_calibration.sets import (
    create_reference_set,
    read_reference_figure,
    reference_detail,
    reference_list,
)

router = APIRouter(prefix="/difficulty-calibration", tags=["difficulty-calibration"])
_PRIVATE_CACHE = "private, no-store"


def _private_json(response: Response) -> None:
    response.headers["Cache-Control"] = _PRIVATE_CACHE


@router.post("/sets", response_model=CreateReferenceResult)
async def create_set(
    body: CreateReferenceInput,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_reference_session),
) -> CreateReferenceResult:
    result = await create_reference_set(
        db, actor=actor, body=body, storage_root=settings.STORAGE_ROOT,
    )
    _private_json(response)
    return result


@router.get("/sets", response_model=ReferenceList)
async def list_sets(
    response: Response,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_reference_session),
) -> ReferenceList:
    result = await reference_list(db, actor=actor, page=page, page_size=page_size)
    _private_json(response)
    return result


@router.get("/sets/{set_id}", response_model=ReferenceView)
async def get_set(
    set_id: UUID,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_reference_session),
) -> ReferenceView:
    result = await reference_detail(db, actor=actor, set_id=set_id)
    _private_json(response)
    return result


@router.post("/sets/{set_id}/labels", response_model=LabelResult)
async def save_label(
    set_id: UUID,
    body: LabelInput,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_reference_session),
) -> LabelResult:
    result = await save_reference_label(db, actor=actor, set_id=set_id, body=body)
    _private_json(response)
    return result


@router.get("/sets/{set_id}/entries/{entry_id}/figures/{figure_id}")
async def reference_figure(
    set_id: UUID,
    entry_id: UUID,
    figure_id: UUID,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_reference_session),
) -> Response:
    raw, mime_type = await read_reference_figure(
        db, actor=actor, set_id=set_id, entry_id=entry_id, figure_id=figure_id,
        storage_root=settings.STORAGE_ROOT,
    )
    return Response(
        content=raw, media_type=mime_type,
        headers={"Cache-Control": _PRIVATE_CACHE, "X-Content-Type-Options": "nosniff"},
    )
