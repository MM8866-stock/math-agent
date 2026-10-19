"""缺失或过期单题向量的幂等补偿任务。"""

import asyncio
from collections.abc import Callable
from contextlib import ExitStack
import logging
import uuid

from sqlalchemy.exc import OperationalError, SQLAlchemyError

from app.clients.embedding import EmbeddingClient, EmbeddingError
from app.database import SyncSessionLocal
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    EmbeddingRefreshScope,
    EmbeddingRepositoryError,
    candidate_embedding_refresh_scope,
    load_embedding_refresh_trace,
    question_embedding_refresh_scope,
    record_embedding_refresh_failure,
    refresh_candidate_embedding,
    refresh_question_embedding,
    resolve_embedding_binding,
    stale_embedding_ids,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.tasks.celery_app import celery_app
from app.utils.tracing import get_trace_id, normalize_trace_id, trace_context


logger = logging.getLogger(__name__)


def try_dispatch_embedding_refresh(
    entity_id: str | uuid.UUID,
    *,
    dispatcher: Callable[[str], object],
    trace_id: str | None = None,
) -> bool:
    """尽力即时派发；失败时由 stale embedding 定时对账补偿。"""

    # The shared Celery publisher adds the header from this context. Keep the
    # dispatcher(str_id) contract for non-Celery callers and lightweight fakes.
    with trace_context(normalize_trace_id(trace_id) or get_trace_id()):
        try:
            dispatcher(str(entity_id))
        except Exception as exc:
            logger.warning(
                "embedding refresh dispatch failed; reconciliation will retry",
                extra={"embedding_entity_id": str(entity_id),
                       "error_type": type(exc).__name__},
            )
            return False
    return True


def _embed(_session, text: str, snapshot: EmbeddingBindingSnapshot) -> list[float]:
    # 凭据解析放在独立短会话：binding/provider/revision 的 FOR UPDATE 行锁
    # 在外部 HTTP 调用开始前就释放。active binding 是全局单行，若在外层
    # refresh 事务里解析，所有刷新任务会在这行锁上串行排队并在 embedding
    # 服务变慢时占满连接池。外层事务持有的 Question 行锁保持不变——失败
    # 记录与并发成功的先后契约依赖它。
    with SyncSessionLocal() as resolve_session:
        try:
            resolved = resolve_embedding_binding(
                resolve_session,
                saved_snapshot=snapshot.to_stage_state(),
            )
        finally:
            resolve_session.rollback()
    client = EmbeddingClient(
        config=resolved.client_config,
        gateway=get_model_http_gateway(),
    )
    return asyncio.run(client.embed([text]))[0]


@celery_app.task(name="app.tasks.refresh_question_embedding", acks_late=False)
def dispatch_question_embedding_refresh(question_id: str):
    """按当前绑定刷新一道正式题的向量。"""
    return _dispatch_embedding_refresh(
        raw_id=question_id,
        owner="question",
        scope_loader=question_embedding_refresh_scope,
        trace_loader=load_embedding_refresh_trace,
        refresh=lambda session, entity_id: refresh_question_embedding(
            session,
            entity_id,
            embed=lambda text, snapshot: _embed(session, text, snapshot),
        ),
    )


@celery_app.task(name="app.tasks.refresh_candidate_embedding", acks_late=False)
def dispatch_candidate_embedding_refresh(candidate_id: str):
    """按当前绑定刷新一道候选题的向量。"""
    return _dispatch_embedding_refresh(
        raw_id=candidate_id,
        owner="candidate",
        scope_loader=candidate_embedding_refresh_scope,
        trace_loader=lambda session, entity_id: load_embedding_refresh_trace(
            session, entity_id, candidate=True
        ),
        refresh=lambda session, entity_id: refresh_candidate_embedding(
            session,
            entity_id,
            embed=lambda text, snapshot: _embed(session, text, snapshot),
        ),
    )


def _dispatch_embedding_refresh(
    *,
    raw_id: str,
    owner: str,
    scope_loader: Callable,
    refresh: Callable,
    trace_loader: Callable | None = None,
):
    try:
        entity_id = uuid.UUID(raw_id)
    except (TypeError, ValueError, AttributeError):
        return _terminal_result(
            owner=owner,
            entity_id=raw_id,
            code="EMBEDDING_ENTITY_ID_INVALID",
            detail="embedding refresh entity id is invalid",
            persisted=False,
        )

    with ExitStack() as contexts:
        return _run_embedding_refresh(
            entity_id, owner=owner, scope_loader=scope_loader, refresh=refresh,
            trace_loader=trace_loader, contexts=contexts,
        )


def _run_embedding_refresh(
    entity_id, *, owner, scope_loader, refresh, trace_loader, contexts
):
    try:
        with SyncSessionLocal() as session:
            scope: EmbeddingRefreshScope | None = None
            try:
                if trace_loader is not None:
                    trace_id = trace_loader(session, entity_id)
                    contexts.enter_context(trace_context(trace_id or entity_id.hex, stage="embedding_refresh"))
                scope = scope_loader(session, entity_id)
                if scope is not None and normalize_trace_id(scope.trace_id):
                    contexts.enter_context(trace_context(scope.trace_id, stage="embedding_refresh"))
                if scope is None:
                    return {
                        "status": "not_found",
                        "owner": owner,
                        "entity_id": str(entity_id),
                    }
                session.rollback()
                refreshed = bool(refresh(session, entity_id))
                return {
                    "status": "succeeded",
                    "owner": owner,
                    "entity_id": str(entity_id),
                    "refreshed": refreshed,
                }
            except EmbeddingError as exc:
                session.rollback()
                if exc.retryable:
                    return _retry_later_result(owner, entity_id, exc.code, str(exc))
                return _persist_terminal_result(
                    session,
                    owner=owner,
                    entity_id=entity_id,
                    scope=scope,
                    code=exc.code,
                    detail=str(exc),
                )
            except EmbeddingRepositoryError as exc:
                trace_id = normalize_trace_id(getattr(exc, "trace_id", None))
                if trace_id:
                    contexts.enter_context(trace_context(trace_id, stage="embedding_refresh"))
                session.rollback()
                if exc.retryable:
                    return _retry_later_result(owner, entity_id, exc.code, str(exc))
                return _persist_terminal_result(
                    session,
                    owner=owner,
                    entity_id=entity_id,
                    scope=exc.scope or scope,
                    code=exc.code,
                    detail=str(exc),
                )
            except OperationalError as exc:
                session.rollback()
                return _retry_later_result(
                    owner,
                    entity_id,
                    "EMBEDDING_DATABASE_UNAVAILABLE",
                    str(exc),
                )
    except OperationalError as exc:
        return _retry_later_result(
            owner,
            entity_id,
            "EMBEDDING_DATABASE_UNAVAILABLE",
            str(exc),
        )


def _persist_terminal_result(
    session,
    *,
    owner: str,
    entity_id: uuid.UUID,
    scope: EmbeddingRefreshScope | None,
    code: str,
    detail: str,
):
    persisted = False
    if scope is not None:
        try:
            failure = record_embedding_refresh_failure(
                session,
                scope,
                error_code=code,
                error_detail=detail,
            )
            persisted = failure is not None
        except (EmbeddingRepositoryError, SQLAlchemyError):
            session.rollback()
    return _terminal_result(
        owner=owner,
        entity_id=str(entity_id),
        code=code,
        detail=detail,
        persisted=persisted,
    )


def _terminal_result(
    *,
    owner: str,
    entity_id: str,
    code: str,
    detail: str,
    persisted: bool,
):
    logger.warning(
        "embedding refresh failed",
        extra={"embedding_entity_id": entity_id, "embedding_owner": owner,
               "error_code": code, "failure_persisted": persisted},
    )
    return {
        "status": "failed",
        "owner": owner,
        "entity_id": entity_id,
        "error": {
            "code": code,
            "detail": detail,
            "retryable": False,
            "persisted": persisted,
        },
    }


def _retry_later_result(
    owner: str,
    entity_id: uuid.UUID,
    code: str,
    detail: str,
):
    logger.warning(
        "embedding refresh will retry during reconciliation",
        extra={"embedding_entity_id": str(entity_id), "embedding_owner": owner,
               "error_code": code},
    )
    return {
        "status": "retry_later",
        "owner": owner,
        "entity_id": str(entity_id),
        "error": {
            "code": code,
            "detail": detail,
            "retryable": True,
        },
    }


@celery_app.task(name="app.tasks.reconcile_stale_embeddings", acks_late=False)
def reconcile_stale_embeddings(limit: int = 100):
    """重新派发内容已变但向量未更新的题目。数据库暂时不可用时返回稍后重试。"""
    try:
        with SyncSessionLocal() as session:
            question_ids, candidate_ids = stale_embedding_ids(session, limit=limit)
    except OperationalError as exc:
        return {
            "status": "retry_later",
            "question_count": 0,
            "candidate_count": 0,
            "error": str(exc),
        }
    dispatched_count = 0
    failed_count = 0
    for candidate, entity_ids, dispatcher in (
        (False, question_ids, dispatch_question_embedding_refresh.delay),
        (True, candidate_ids, dispatch_candidate_embedding_refresh.delay),
    ):
        for entity_id in entity_ids:
            try:
                with SyncSessionLocal() as session:
                    trace_id = load_embedding_refresh_trace(session, entity_id, candidate=candidate)
                # Never inherit the reconciliation task's trace, including old rows.
                with trace_context(trace_id or entity_id.hex, stage="embedding_refresh_dispatch"):
                    dispatched = try_dispatch_embedding_refresh(entity_id, dispatcher=dispatcher)
            except OperationalError:
                failed_count += 1
                continue
            if dispatched:
                dispatched_count += 1
            else:
                failed_count += 1
    return {
        "status": "dispatched",
        "question_count": len(question_ids),
        "candidate_count": len(candidate_ids),
        "dispatched_count": dispatched_count,
        "failed_count": failed_count,
    }
