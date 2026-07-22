"""Embedding 全量重建 Celery 任务。"""

import asyncio
import uuid

from sqlalchemy import select

from app.clients.embedding import EmbeddingClient
from app.database import SyncSessionLocal
from app.models import (
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
)
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    resolve_embedding_binding,
)
from app.services.settings.embedding_rebuilds import (
    _rebuild_owns_binding,
    embedding_text,
    recoverable_embedding_rebuild_ids,
    run_embedding_rebuild,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.dispatch_embedding_rebuild")
def dispatch_embedding_rebuild(rebuild_id: str):
    parsed_id = uuid.UUID(rebuild_id)
    with SyncSessionLocal() as session:
        rebuild = session.get(EmbeddingRebuildJob, parsed_id)
        if rebuild is None or rebuild.status in {
            EmbeddingRebuildStatus.completed,
            EmbeddingRebuildStatus.cancelled,
        }:
            return
        if rebuild.cancel_requested:
            run_embedding_rebuild(
                session,
                parsed_id,
                embed=lambda question: [],
            )
            return
        try:
            client = None

            def embed_many(questions, *, cancel_requested, heartbeat):
                nonlocal client
                if client is None:
                    current = session.get(EmbeddingRebuildJob, parsed_id)
                    binding = session.get(ModelBinding, current.new_binding_id)
                    provider = session.get(ModelProvider, binding.provider_id)
                    revision = session.scalar(
                        select(ModelProviderRevision).where(
                            ModelProviderRevision.provider_id == provider.id,
                            ModelProviderRevision.provider_version == provider.version,
                        )
                    )
                    snapshot = EmbeddingBindingSnapshot.from_models(binding, revision)
                    resolved = resolve_embedding_binding(
                        session,
                        saved_snapshot=snapshot.to_stage_state(),
                    )
                    client = EmbeddingClient(
                        config=resolved.client_config,
                        gateway=get_model_http_gateway(),
                    )
                return asyncio.run(
                    client.embed(
                        [embedding_text(question) for question in questions],
                        cancel_requested=cancel_requested,
                        heartbeat=heartbeat,
                    )
                )

            run_embedding_rebuild(
                session,
                parsed_id,
                embed_many=embed_many,
            )
        except Exception:
            session.rollback()
            rebuild = session.get(EmbeddingRebuildJob, parsed_id, with_for_update=True)
            if rebuild is None or rebuild.status in {
                EmbeddingRebuildStatus.completed,
                EmbeddingRebuildStatus.cancelled,
            }:
                return
            binding = session.get(
                ModelBinding, rebuild.new_binding_id, with_for_update=True
            )
            old_binding = session.get(
                ModelBinding, rebuild.old_binding_id, with_for_update=True
            )
            if rebuild.status is EmbeddingRebuildStatus.failed:
                session.rollback()
                return
            owns_binding = _rebuild_owns_binding(session, rebuild)
            if (
                not owns_binding
                or old_binding is None
                or old_binding.status is not ModelBindingStatus.active
                or (binding is not None and binding.status is ModelBindingStatus.active)
            ):
                rebuild.status = EmbeddingRebuildStatus.failed
                rebuild.failed_count = max(rebuild.failed_count, 1)
                rebuild.current_error = (
                    "embedding rebuild was superseded"
                    if not owns_binding
                    else "active embedding binding changed"
                )
                session.commit()
                return
            rebuild.status = EmbeddingRebuildStatus.failed
            rebuild.current_error = "embedding rebuild worker failed"
            rebuild.failed_count = max(rebuild.failed_count, 1)
            if binding is not None:
                binding.status = ModelBindingStatus.failed
            session.commit()


@celery_app.task(name="app.tasks.reconcile_embedding_rebuilds")
def reconcile_embedding_rebuilds(limit: int = 100):
    with SyncSessionLocal() as session:
        rebuild_ids = recoverable_embedding_rebuild_ids(session, limit=limit)
    for rebuild_id in rebuild_ids:
        dispatch_embedding_rebuild.delay(str(rebuild_id))
    return {"dispatched_count": len(rebuild_ids)}
