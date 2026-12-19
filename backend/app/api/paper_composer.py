"""私有条件组卷 HTTP：只组织输入、已验证身份、独立会话和响应。"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.config import settings
from app.schemas.paper_composer import (
    ComposerIdentityView,
    GenerateInput,
    GenerationResult,
    OptionsDTO,
    PaperListView,
    PaperView,
    SaveInput,
)
from app.services.paper_composer import papers, previews
from app.services.paper_composer.options import composer_options
from app.services.paper_composer.papers import PaperState
from app.services.paper_composer.session import get_composer_session
from app.services.paper_composer.types import ComposerSubject

router = APIRouter(tags=["paper-composer"])
_PRIVATE_CACHE = "private, no-store"


def _private_json(response: Response) -> None:
    response.headers["Cache-Control"] = _PRIVATE_CACHE


@router.post("/paper-composer/previews", response_model=GenerationResult)
async def create_preview(
    body: GenerateInput,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> GenerationResult:
    result = await previews.generate_preview(
        db, actor=actor, body=body, storage_root=settings.STORAGE_ROOT,
    )
    _private_json(response)
    return result


@router.get("/paper-composer/previews/{paper_id}", response_model=PaperView)
async def get_preview(
    paper_id: UUID,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> PaperView:
    result = await papers.paper_detail(db, actor=actor, paper_id=paper_id, state="preview")
    _private_json(response)
    return result


@router.post("/paper-composer/previews/{paper_id}/save", response_model=PaperView)
async def save_preview(
    paper_id: UUID,
    body: SaveInput,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> PaperView:
    result = await papers.save_preview(
        db, actor=actor, paper_id=paper_id, body=body, storage_root=settings.STORAGE_ROOT,
    )
    _private_json(response)
    return result


@router.get("/composed-papers", response_model=PaperListView)
async def list_composed_papers(
    response: Response,
    subject: ComposerSubject | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> PaperListView:
    result = await papers.list_papers(
        db, actor=actor, page=page, page_size=page_size, subject=subject,
    )
    _private_json(response)
    return result


@router.get("/composed-papers/{paper_id}", response_model=PaperView)
async def get_composed_paper(
    paper_id: UUID,
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> PaperView:
    result = await papers.paper_detail(db, actor=actor, paper_id=paper_id, state="saved")
    _private_json(response)
    return result


async def _figure_response(
    db: AsyncSession, *, actor: Identity, paper_id: UUID, item_id: UUID,
    figure_id: UUID, state: PaperState,
) -> Response:
    content, mime_type = await papers.read_figure(
        db, actor=actor, paper_id=paper_id, item_id=item_id, figure_id=figure_id,
        state=state, storage_root=settings.STORAGE_ROOT,
    )
    return Response(
        content=content, media_type=mime_type,
        headers={"Cache-Control": _PRIVATE_CACHE, "X-Content-Type-Options": "nosniff"},
    )


@router.get("/paper-composer/previews/{paper_id}/items/{item_id}/figures/{figure_id}")
async def get_preview_figure(
    paper_id: UUID,
    item_id: UUID,
    figure_id: UUID,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> Response:
    return await _figure_response(
        db, actor=actor, paper_id=paper_id, item_id=item_id, figure_id=figure_id, state="preview",
    )


@router.get("/composed-papers/{paper_id}/items/{item_id}/figures/{figure_id}")
async def get_composed_paper_figure(
    paper_id: UUID,
    item_id: UUID,
    figure_id: UUID,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> Response:
    return await _figure_response(
        db, actor=actor, paper_id=paper_id, item_id=item_id, figure_id=figure_id, state="saved",
    )


@router.get("/paper-composer/options", response_model=OptionsDTO)
async def get_options(
    response: Response,
    subject: ComposerSubject = Query(default="math"),
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> OptionsDTO:
    result = await composer_options(db, subject=subject)
    _private_json(response)
    return result


@router.get("/paper-composer/identity", response_model=ComposerIdentityView)
async def get_identity(
    response: Response,
    actor: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_composer_session),
) -> ComposerIdentityView:
    _private_json(response)
    return ComposerIdentityView(user_id=actor.user_id, role=actor.role.value)
