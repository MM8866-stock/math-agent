"""Embedding 全量重建 Celery 任务。"""

import asyncio
import logging
import uuid

from app.clients.embedding import EmbeddingClient
from app.database import SyncSessionLocal
from app.models import (
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProviderRevision,
)
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    resolve_embedding_binding,
)
from app.services.settings.embedding_rebuilds import (
    _rebuild_owns_binding,
    embedding_text,
    ensure_rebuild_trace,
    recoverable_embedding_rebuild_ids,
    run_embedding_rebuild,
)
from app.services.settings.rebuild_outbox import (
    drain_rebuild_outbox,
    requeue_rebuild_outbox,
    utcnow,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.tasks.celery_app import celery_app
from app.utils.tracing import trace_context

logger = logging.getLogger(__name__)


@celery_app.task(name="app.tasks.dispatch_embedding_rebuild")
def dispatch_embedding_rebuild(rebuild_id: str):
    """推进一次向量重建。已完成或已取消的任务直接跳过；已请求取消则只做收尾。"""
    parsed_id = uuid.UUID(rebuild_id)
    with SyncSessionLocal() as session:
        rebuild = session.get(EmbeddingRebuildJob, parsed_id, with_for_update=True, populate_existing=True)
        if rebuild is None or rebuild.status in {
            EmbeddingRebuildStatus.completed,
            EmbeddingRebuildStatus.cancelled,
        }:
            return
        previous_trace = getattr(rebuild, "trace_id", None)
        trace_id = ensure_rebuild_trace(rebuild)
        if previous_trace != trace_id:
            session.commit()
        with trace_context(trace_id, stage="embedding_rebuild"):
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
                        client = _rebuild_embedding_client(parsed_id)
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
            except Exception as exc:
                logger.warning(
                    "embedding rebuild worker failed",
                    extra={"rebuild_id": str(parsed_id), "error_type": type(exc).__name__},
                )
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


def _rebuild_embedding_client(rebuild_id: uuid.UUID) -> EmbeddingClient:
    """Resolve credentials under short locks, then release them before HTTP."""
    with SyncSessionLocal() as config_session:
        try:
            rebuild = config_session.get(EmbeddingRebuildJob, rebuild_id)
            if rebuild is None:
                raise RuntimeError("embedding rebuild not found")
            binding = config_session.get(ModelBinding, rebuild.new_binding_id)
            if binding is None:
                raise RuntimeError("embedding rebuild binding not found")
            revision = config_session.get(
                ModelProviderRevision,
                binding.provider_revision_id,
            )
            if revision is None:
                raise RuntimeError("embedding rebuild provider revision not found")
            snapshot = EmbeddingBindingSnapshot.from_models(binding, revision)
            resolved = resolve_embedding_binding(
                config_session,
                saved_snapshot=snapshot.to_stage_state(),
            )
        finally:
            # ``resolve_embedding_binding`` locks binding/provider/revision.
            # The resulting client config is immutable, so never retain those
            # locks while the provider request is in flight.
            config_session.rollback()
    return EmbeddingClient(
        config=resolved.client_config,
        gateway=get_model_http_gateway(),
    )


@celery_app.task(name="app.tasks.reconcile_embedding_rebuilds")
def reconcile_embedding_rebuilds(limit: int = 100):
    """先提交可恢复的 outbox，再派发。派发必须发生在提交之后，避免工人看到被回滚的消息。"""
    now = utcnow()
    with SyncSessionLocal() as session:
        rebuild_ids = recoverable_embedding_rebuild_ids(session, limit=limit)
        for rebuild_id in rebuild_ids:
            requeue_rebuild_outbox(session, rebuild_id=rebuild_id, now=now)
        # 恢复决定必须先提交再派发，否则工人可能看到随后回滚的 outbox 状态。
        session.commit()
        dispatched_count = drain_rebuild_outbox(
            session,
            dispatcher=lambda rebuild_id: dispatch_embedding_rebuild.delay(rebuild_id),
            now=now,
            limit=limit,
        )
    return {"dispatched_count": dispatched_count}
