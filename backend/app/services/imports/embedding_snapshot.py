"""导入准入的不可变向量配置快照；普通重试保留，显式 current 重处理重新选择。"""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ImportJob,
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


def replace_embedding_binding_snapshot(
    job: ImportJob, snapshot: dict[str, object]
) -> bool:
    """更新本次配置；配置变化时废弃向量及其下游阶段的完成标记。

    已落库的历史向量无需删除：新命名空间隔离旧向量，同一命名空间则由
    向量阶段全量覆盖。PDF、OCR、切题产物和审核策略保持不变。
    """
    inputs = dict(job.stage_inputs or {})
    if inputs.get("embedding_binding_snapshot") == snapshot:
        return False
    inputs["embedding_binding_snapshot"] = dict(snapshot)
    job.stage_inputs = inputs
    states = dict(job.stage_states or {})
    outputs = dict(job.stage_outputs or {})
    for stage in ("embedding", "deduplicating", "routing"):
        states.pop(stage, None)
        outputs.pop(stage, None)
    job.stage_states = states
    job.stage_outputs = outputs
    job.progress = min(job.progress or Decimal("0"), Decimal("0.5000"))
    return True


async def freeze_embedding_binding_snapshot(db: AsyncSession) -> dict[str, object]:
    return await db.run_sync(freeze_embedding_binding_snapshot_sync)


def freeze_embedding_binding_snapshot_sync(db) -> dict[str, object]:
    """记录当前可用配置；这是准入/执行记录，不是后续重试的配置来源。"""
    binding = db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.is_enabled.is_(True),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active question embedding binding is required before creating an import job",
        )
    provider = db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if provider is None or not provider.is_enabled:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active question embedding provider is unavailable",
        )
    provider_revision = db.scalar(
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
