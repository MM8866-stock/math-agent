"""缺失或过期单题向量的幂等补偿任务。"""

import asyncio
import uuid

from app.clients.embedding import EmbeddingClient
from app.database import SyncSessionLocal
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    refresh_candidate_embedding,
    refresh_question_embedding,
    resolve_embedding_binding,
    stale_embedding_ids,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.tasks.celery_app import celery_app


def _embed(session, text: str, snapshot: EmbeddingBindingSnapshot) -> list[float]:
    resolved = resolve_embedding_binding(
        session,
        saved_snapshot=snapshot.to_stage_state(),
    )
    client = EmbeddingClient(
        config=resolved.client_config,
        gateway=get_model_http_gateway(),
    )
    return asyncio.run(client.embed([text]))[0]


@celery_app.task(
    name="app.tasks.refresh_question_embedding",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=5,
)
def dispatch_question_embedding_refresh(question_id: str):
    parsed_id = uuid.UUID(question_id)
    with SyncSessionLocal() as session:
        return refresh_question_embedding(
            session,
            parsed_id,
            embed=lambda text, snapshot: _embed(session, text, snapshot),
        )


@celery_app.task(
    name="app.tasks.refresh_candidate_embedding",
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    max_retries=5,
)
def dispatch_candidate_embedding_refresh(candidate_id: str):
    parsed_id = uuid.UUID(candidate_id)
    with SyncSessionLocal() as session:
        return refresh_candidate_embedding(
            session,
            parsed_id,
            embed=lambda text, snapshot: _embed(session, text, snapshot),
        )


@celery_app.task(name="app.tasks.reconcile_stale_embeddings")
def reconcile_stale_embeddings(limit: int = 100):
    with SyncSessionLocal() as session:
        question_ids, candidate_ids = stale_embedding_ids(session, limit=limit)
    for question_id in question_ids:
        dispatch_question_embedding_refresh.delay(str(question_id))
    for candidate_id in candidate_ids:
        dispatch_candidate_embedding_refresh.delay(str(candidate_id))
    return {
        "question_count": len(question_ids),
        "candidate_count": len(candidate_ids),
    }
