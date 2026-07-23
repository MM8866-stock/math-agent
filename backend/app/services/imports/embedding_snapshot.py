"""导入任务创建时冻结题目向量绑定版本。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
)
from app.services.questions.embeddings import (
    EMBEDDING_NAMESPACE_QUARANTINED,
    EmbeddingBindingSnapshot,
    EmbeddingRepositoryError,
    QUESTION_EMBEDDING_PURPOSE,
)
from app.utils.errors import BusinessError, ErrorCode


async def freeze_embedding_binding_snapshot(db: AsyncSession) -> dict[str, object]:
    binding = await db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.is_enabled.is_(True),
        )
        .with_for_update()
    )
    if binding is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active question embedding binding is required before creating an import job",
        )
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
    )
    if provider is None or not provider.is_enabled:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active question embedding provider is unavailable",
        )
    provider_revision = await db.scalar(
        select(ModelProviderRevision)
        .where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
        .with_for_update()
    )
    if provider_revision is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active question embedding provider revision is unavailable",
        )
    try:
        return EmbeddingBindingSnapshot.from_models(binding, provider_revision).to_stage_state()
    except EmbeddingRepositoryError as exc:
        if exc.code == EMBEDDING_NAMESPACE_QUARANTINED:
            raise BusinessError(
                ErrorCode.EMBEDDING_NAMESPACE_QUARANTINED,
                str(exc),
                details={"retryable": False, "reprocess_required": True},
            ) from exc
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Active question embedding binding is invalid",
        ) from exc
