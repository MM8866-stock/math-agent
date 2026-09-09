"""导入任务创建时冻结题目向量绑定版本。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
)
from app.services.questions.embeddings import (
    EMBEDDING_NAMESPACE_QUARANTINED,
    EmbeddingBindingSnapshot,
    EmbeddingRepositoryError,
    QUESTION_EMBEDDING_PURPOSE,
)
from app.services.settings.binding_references import acquire_snapshot_reference
from app.services.settings.purpose_controls import check_admission, resolve_purpose
from app.utils.errors import BusinessError, ErrorCode


async def freeze_embedding_binding_snapshot(db: AsyncSession) -> dict[str, object]:
    await db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == QUESTION_EMBEDDING_PURPOSE)
        .with_for_update()
    )
    selection = await db.run_sync(lambda session: resolve_purpose(session, QUESTION_EMBEDDING_PURPOSE))
    if selection.mode != "managed":
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "Active question embedding binding is required")
    await db.run_sync(lambda session: check_admission(session, selection))
    binding = await db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.id == selection.binding_id,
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
            ModelProviderRevision.id == binding.provider_revision_id,
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.revoked_at.is_(None),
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


async def register_import_job_embedding_reference(db: AsyncSession, job) -> None:
    snapshot = (job.stage_inputs or {}).get("embedding_binding_snapshot")
    if not isinstance(snapshot, Mapping):
        return
    if not snapshot.get("binding_id") or not snapshot.get("provider_revision_id"):
        # 与 0026 回填一致：缺少绑定/修订标识的快照无法指向任何向量空间，
        # 不登记引用；向量阶段会以 EMBEDDING_SNAPSHOT_INVALID 明确失败。
        return
    owner_id = job.id
    payload = dict(snapshot)

    def _register(session) -> None:
        acquire_snapshot_reference(
            session,
            snapshot=payload,
            owner_type="import_job",
            owner_id=owner_id,
            execution_token=uuid.uuid4(),
        )

    await db.run_sync(_register)
