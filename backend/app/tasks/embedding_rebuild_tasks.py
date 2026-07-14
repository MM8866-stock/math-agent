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
    embedding_text,
    run_embedding_rebuild,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.dispatch_embedding_rebuild")
def dispatch_embedding_rebuild(rebuild_id: str):
    parsed_id = uuid.UUID(rebuild_id)
    with SyncSessionLocal() as session:
        rebuild = session.get(EmbeddingRebuildJob, parsed_id)
        if rebuild is None or rebuild.status is EmbeddingRebuildStatus.completed:
            return
        if rebuild.cancel_requested:
            run_embedding_rebuild(
                session,
                parsed_id,
                embed=lambda question: [],
            )
            return
        try:
            binding = session.get(ModelBinding, rebuild.new_binding_id)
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

            def embed(question):
                return asyncio.run(client.embed([embedding_text(question)]))[0]

            run_embedding_rebuild(session, parsed_id, embed=embed)
        except Exception:
            session.rollback()
            rebuild = session.get(EmbeddingRebuildJob, parsed_id, with_for_update=True)
            if rebuild is None:
                return
            binding = session.get(ModelBinding, rebuild.new_binding_id, with_for_update=True)
            rebuild.status = EmbeddingRebuildStatus.failed
            rebuild.current_error = "embedding rebuild worker failed"
            rebuild.failed_count = max(rebuild.failed_count, 1)
            if binding is not None:
                binding.status = ModelBindingStatus.failed
            session.commit()
