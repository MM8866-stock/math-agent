"""管理员系统设置接口。"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, require_admin
from app.database import get_async_session
from app.schemas.settings import (
    ReviewPolicyResponse,
    ReviewPolicyRestore,
    ReviewPolicyUpdate,
)
from app.services.settings.review_policy import (
    get_or_create_review_policy,
    restore_default_review_policy,
    update_review_policy,
)

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("/review-policy", response_model=ReviewPolicyResponse)
async def get_review_policy(
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await get_or_create_review_policy(db, actor=actor)


@router.put("/review-policy", response_model=ReviewPolicyResponse)
async def put_review_policy(
    body: ReviewPolicyUpdate,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await update_review_policy(db, body=body, actor=actor)


@router.post(
    "/review-policy/restore-defaults",
    response_model=ReviewPolicyResponse,
)
async def restore_review_policy_defaults(
    body: ReviewPolicyRestore,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await restore_default_review_policy(
        db,
        expected_version=body.version,
        actor=actor,
    )
