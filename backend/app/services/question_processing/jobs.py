"""初加工持久任务：发布事务留待办；配置与输入一次冻结；读操作无副作用。"""

import hashlib
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, func

from app.models import (ModelBinding, ModelBindingStatus, ModelProvider,
                        ModelProviderModel, ModelProviderRevision)
from app.models.question_metadata import MetadataTaxonomyVersion, MetadataTaxonomyEntry
from app.models.question_processing import QuestionProcessingRun, QuestionProcessingResult, QuestionProcessingIdempotencyKey
from app.clients.split_constants import QUESTION_ENRICHMENT_PURPOSE, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE, REVIEW_PURPOSE
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.config import settings
from app.services.metadata.snapshot import canonical_hash, figure_snapshot_query
from app.services.questions.embeddings import EmbeddingBindingSnapshot, EmbeddingRepositoryError
from app.services.settings.model_capabilities import RUNTIME_FIELDS, revision_capabilities, model_request_parameters
from app.services.settings.process_policies import current_policy_sync
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import get_trace_id, new_trace_id

ACTIVE = ("queued", "running")
SCHEMA_VERSION = "question-enrichment-v1"


def now():
    return datetime.now(timezone.utc)


def snapshot_sync(db, question):
    rows = db.execute(figure_snapshot_query(question.id)).all()
    figures = [{"position": ref.position, "artifact_id": str(ref.artifact_id), "role": ref.role,
                "path": ref.path, "content_checksum": artifact.checksum, "mime_type": mime}
               for ref, artifact, mime in rows]
    payload = {key: getattr(question, key) for key in
               ("subject", "question_type", "stem_text", "options_json", "answer_text", "solution_text", "formulas")}
    payload["question_type"] = getattr(payload["question_type"], "value", payload["question_type"])
    payload.update(schema_version=SCHEMA_VERSION, question_id=str(question.id), figures=figures)
    return payload


def freeze_binding_sync(db, purpose):
    role = QUESTION_EMBEDDING_PURPOSE if purpose == QUESTION_RETRIEVAL_EMBEDDING_PURPOSE else REVIEW_PURPOSE
    binding = db.scalar(select(ModelBinding).where(ModelBinding.purpose == role,
                         ModelBinding.status == ModelBindingStatus.active).execution_options(populate_existing=True))
    if binding is None or not binding.is_enabled:
        return None
    provider = db.get(ModelProvider, binding.provider_id, populate_existing=True)
    if provider is None or not provider.is_enabled:
        return None
    revision = db.scalar(select(ModelProviderRevision).where(
        ModelProviderRevision.provider_id == provider.id,
        ModelProviderRevision.provider_version == provider.version).execution_options(populate_existing=True))
    model = db.scalar(select(ModelProviderModel).where(ModelProviderModel.provider_id == provider.id,
        ModelProviderModel.model_id == binding.model_name, ModelProviderModel.is_configured.is_(True)))
    if (revision is None or revision.revoked_at is not None or not revision.api_key_ciphertext
            or not revision.api_base_url or model is None):
        return None
    binding_parameters = binding.parameters or {}
    is_embedding = purpose == QUESTION_RETRIEVAL_EMBEDDING_PURPOSE
    policy_version = None
    capabilities = revision_capabilities(revision, binding.model_name)
    if is_embedding:
        if not model.supports_embeddings:
            return None
        try:
            embedding = EmbeddingBindingSnapshot.from_models(binding, revision)
        except EmbeddingRepositoryError:
            return None
        parameters = {
            "api_path": embedding.api_path,
            "max_input_tokens": embedding.max_input_tokens,
            "timeout_seconds": embedding.timeout_seconds,
        }
    else:
        if not model.supports_chat:
            return None
        capabilities.update({key: getattr(model, key) for key in RUNTIME_FIELDS})
        try:
            policy = current_policy_sync(db, REVIEW_PURPOSE, operation=purpose)
            parameters = model_request_parameters(
                {**policy.parameters, "api_path": binding_parameters.get("api_path", "/chat/completions")},
                capabilities,
            )
        except BusinessError:
            return None
        policy_version = policy.version
    return {"purpose": purpose, "role": role, "binding_id": str(binding.id), "config_version": binding.config_version,
            "provider_id": str(provider.id), "revision_id": str(revision.id), "provider_version": provider.version,
            "model_name": binding.model_name, "parameters": parameters, "process_policy_version": policy_version,
            "supports_images": capabilities.get("supports_images") is True,
            "embedding_space": retrieval_space(binding, revision) if is_embedding else None}


def retrieval_space(binding, revision):
    namespace = canonical_hash({
        "binding_id": str(binding.id),
        "binding_space": binding.embedding_version,
        "endpoint": revision.api_base_url,
        "protocol": revision.api_style or "chat_completions",
    })
    return f"retrieval-v1:{namespace}"


def freeze_config_sync(db):
    config = {"protocol_version": SCHEMA_VERSION, "model": freeze_binding_sync(db, QUESTION_ENRICHMENT_PURPOSE),
              "embedding": freeze_binding_sync(db, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE)}
    catalog = db.scalar(select(MetadataTaxonomyVersion).where(MetadataTaxonomyVersion.status == "published",
        MetadataTaxonomyVersion.subject == "math").order_by(MetadataTaxonomyVersion.published_at.desc()).limit(1))
    if catalog is not None:
        entries = db.scalars(select(MetadataTaxonomyEntry).where(MetadataTaxonomyEntry.taxonomy_version_id == catalog.id)
                             .order_by(MetadataTaxonomyEntry.sort_order, MetadataTaxonomyEntry.stable_id)).all()
        config["catalog"] = {entry.stable_id: {"name": entry.name, "category": entry.category,
            "course_scope": entry.course_scope, "description": entry.description} for entry in entries}
        config["catalog_version"] = catalog.version_key
        config["catalog_hash"] = catalog.content_hash
    else:
        config["catalog"] = None
    return config


def enqueue_sync(
    db,
    question,
    *,
    idempotency_key,
    requested_by=None,
    automatic: bool = False,
):
    """调用者先锁题目；发布的新题尚无竞争。同事务持久化，不接触 broker。"""
    config = freeze_config_sync(db) if automatic else None
    if config is not None and config["model"] is None:
        return None
    payload = snapshot_sync(db, question)
    input_hash = canonical_hash(payload)
    # 同题由 Question 锁串行；独立键锁把跨题抢用同一键也变为稳定冲突，而非唯一约束500。
    key_lock = int.from_bytes(hashlib.sha256(f"question-processing-key:{idempotency_key}".encode()).digest()[:8],
                              byteorder="big", signed=True)
    db.execute(select(func.pg_advisory_xact_lock(key_lock)))
    accepted_key = db.get(QuestionProcessingIdempotencyKey, idempotency_key)
    previous = db.get(QuestionProcessingRun, accepted_key.run_id) if accepted_key else None
    if previous:
        if previous.question_id != question.id or previous.input_hash != input_hash:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "幂等键已用于不同题目或输入")
        return previous
    active = db.scalar(select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id,
                                                         QuestionProcessingRun.status.in_(ACTIVE)))
    if active:
        if active.input_hash != input_hash:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "活跃任务属于旧输入，请刷新后重新分析")
        db.add(QuestionProcessingIdempotencyKey(idempotency_key=idempotency_key, run_id=active.id))
        db.flush()
        return active
    if config is None:
        config = freeze_config_sync(db)
    run = QuestionProcessingRun(id=uuid.uuid4(), question_id=question.id, idempotency_key=idempotency_key,
        trace_id=get_trace_id() or new_trace_id(), input_hash=input_hash, input_snapshot=payload,
        config_snapshot=config, status="queued", generation=0, attempts=0, requested_by=requested_by)
    db.add(run)
    db.flush()
    db.add(QuestionProcessingIdempotencyKey(idempotency_key=idempotency_key, run_id=run.id))
    projection = db.get(QuestionProcessingResult, question.id)
    if projection:
        projection.valid = False
    db.flush()
    return run


def enqueue_on_publish_sync(db, question):
    if settings.QUESTION_PROCESSING_AUTO_ON_PUBLISH:
        return enqueue_sync(db, question, idempotency_key=f"publish:{question.id}", automatic=True)
    return None


async def invalidate(db, question_id):
    """正文或规范附图变化后撤销检索投影，保留历史，阻断旧执行代次。"""
    projection = await db.get(QuestionProcessingResult, question_id)
    if projection:
        projection.valid = False
    runs = (await db.scalars(select(QuestionProcessingRun).where(
        QuestionProcessingRun.question_id == question_id, QuestionProcessingRun.status.in_(ACTIVE)).with_for_update())).all()
    for run in runs:
        run.status = "stale"
        run.generation += 1
        run.finished_at = now()
        run.lease_expires_at = None
        run.error_code = "input_changed"
        run.error_message = "题目内容已改变，请显式重新分析"


def run_view(run):
    if run is None:
        return None
    config = run.config_snapshot or {}
    return {"id": str(run.id), "status": run.status, "input_hash": run.input_hash,
            "created_at": run.created_at, "started_at": run.started_at, "finished_at": run.finished_at,
            "attempts": run.attempts, "error_code": run.error_code, "error_message": run.error_message,
            "protocol_version": config.get("protocol_version"), "catalog_version": config.get("catalog_version"),
            "model": {key: config["model"].get(key) for key in ("model_name", "config_version", "process_policy_version")}
                     if config.get("model") else None, "result": run.result}


async def detail(db, question):
    payload = await db.run_sync(lambda sync: snapshot_sync(sync, question))
    current_hash = canonical_hash(payload)
    run = await db.scalar(select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id)
                          .order_by(QuestionProcessingRun.created_at.desc(), QuestionProcessingRun.id.desc()).limit(1))
    projection = await db.get(QuestionProcessingResult, question.id)
    state = "pending" if run is None else run.status
    if run and run.input_hash != current_hash:
        state = "stale"
    if projection and not projection.valid and state in ("ready", "needs_review"):
        state = "stale"
    index_status, index_error = "unavailable", projection.index_error if projection else None
    if projection and projection.embedding is not None:
        if not projection.valid or projection.input_hash != current_hash:
            index_error = "题目内容或加工任务已变化，旧索引已退出有效检索，请显式重新分析"
        else:
            current_embedding = await db.run_sync(lambda sync: freeze_binding_sync(sync, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE))
            if current_embedding is None:
                index_error = "当前向量模型不可用，请检查模型服务中心配置"
            elif not projection.embedding_space or projection.embedding_space != current_embedding["embedding_space"]:
                index_error = "索引与当前检索模型空间不匹配，请显式重新分析；不会自动回填"
            else:
                index_status, index_error = "ready", None
    return {"question_id": str(question.id), "version": question.version, "input_hash": current_hash,
            "status": state, "run": run_view(run),
            "index_status": index_status, "index_error": index_error,
            "settings_url": "/settings/models"}
