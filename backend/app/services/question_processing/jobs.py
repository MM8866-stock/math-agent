"""初加工持久任务：发布事务留待办；配置与输入一次冻结；读操作无副作用。"""

import hashlib
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, func, or_, update

from app.models import (ModelBinding, ModelBindingStatus, ModelProvider,
                        ModelProviderModel, ModelProviderRevision)
from app.models.question_metadata import MetadataTaxonomyVersion, MetadataTaxonomyEntry, QuestionMetadataRun
from app.models.question_processing import QuestionProcessingRun, QuestionProcessingResult, QuestionProcessingIdempotencyKey
from app.clients.split_constants import (QUESTION_ENRICHMENT_PURPOSE, QUESTION_ENRICHMENT_VERSION,
                                         QUESTION_RETRIEVAL_EMBEDDING_PURPOSE, SOLUTION_GENERATION_PURPOSE)
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.config import settings
from app.schemas.process_policy import fixed_parameters
from app.services.question_processing.schemas import CARD_VERSION, SolutionPreview, needs_review
from app.services.metadata.snapshot import preferred_rubric_query, canonical_hash, figure_snapshot_query, rubric_snapshot_sync
from app.services.questions.content_provenance import question_content_provenance
from app.services.questions.embeddings import EmbeddingBindingSnapshot, EmbeddingRepositoryError
from app.services.settings.model_capabilities import RUNTIME_FIELDS, revision_capabilities, model_request_parameters
from app.services.settings.process_policies import current_policy_sync
from app.services.subjects import is_math_subject, subject_zh_name
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import get_trace_id, new_trace_id

ACTIVE = ("queued", "running")
AWAITING_DECISION = "awaiting_decision"
DECIDABLE = (AWAITING_DECISION, "failed", "stale")
SCHEMA_VERSION = QUESTION_ENRICHMENT_VERSION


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
    # AI 输出不能在下一轮作为原解析证据，也不能让本轮结果刚补入就过期。
    provenance = question_content_provenance(question)
    for key in ("answer", "solution"):
        field = f"{key}_text"
        if provenance.get(key, {}).get("source") == "ai_generated" or not (payload[field] or "").strip():
            payload[field] = None
    payload.update(schema_version=SCHEMA_VERSION, question_id=str(question.id), figures=figures)
    return payload


def model_role(purpose):
    return {QUESTION_ENRICHMENT_PURPOSE: SOLUTION_GENERATION_PURPOSE,
            QUESTION_RETRIEVAL_EMBEDDING_PURPOSE: QUESTION_EMBEDDING_PURPOSE}[purpose]


def freeze_binding_sync(db, purpose):
    role = model_role(purpose)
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
            policy = current_policy_sync(db, role, operation=purpose)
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


def latest_metadata(db, question_id, *, status=None):
    query = select(QuestionMetadataRun).where(QuestionMetadataRun.question_id == question_id)
    if status is not None:
        query = query.where(QuestionMetadataRun.status == status)
    return db.scalar(query.order_by(QuestionMetadataRun.created_at.desc(), QuestionMetadataRun.id.desc()).limit(1))


def freeze_config_sync(db, question, *, mode="full", solution_thinking_level=None):
    config = {"mode": mode, "protocol_version": SCHEMA_VERSION, "card_version": CARD_VERSION,
              "model": freeze_binding_sync(db, QUESTION_ENRICHMENT_PURPOSE),
              "embedding": freeze_binding_sync(db, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE)}
    prior = latest_metadata(db, question.id)
    # 新的完整生成按本题解法判断课程范围。仅解答任务仍需原范围校验历史标注。
    config.update(prior_metadata_run_id=str(prior.id) if prior else None, prior_course_scope=None)
    if mode == "solution":
        scope_prior = prior if prior is not None and prior.status == "succeeded" else latest_metadata(db, question.id, status="succeeded")
        config["prior_course_scope"] = scope_prior.course_scope if scope_prior else None
        config["solution_thinking_level"] = solution_thinking_level
        if config["model"] is not None:
            parameters = config["model"]["parameters"]
            # 解答任务独立使用 180 秒预算。
            parameters["timeout_seconds"] = fixed_parameters(SOLUTION_GENERATION_PURPOSE).get("timeout_seconds", 180)
            if solution_thinking_level is not None:
                parameters["thinking_level"] = solution_thinking_level
        return config
    rubric = db.scalar(preferred_rubric_query(question))
    if rubric is not None:
        dimensions = rubric_snapshot_sync(db, rubric.id)
        config.update(rubric_id=str(rubric.id), rubric_version_key=rubric.version_key,
                      rubric_hash=rubric.content_hash, rubric=dimensions)
    catalog = db.scalar(select(MetadataTaxonomyVersion).where(MetadataTaxonomyVersion.status == "published",
        MetadataTaxonomyVersion.subject == "math").order_by(MetadataTaxonomyVersion.published_at.desc()).limit(1))
    if catalog is not None:
        entries = db.scalars(select(MetadataTaxonomyEntry).where(MetadataTaxonomyEntry.taxonomy_version_id == catalog.id)
                             .order_by(MetadataTaxonomyEntry.sort_order, MetadataTaxonomyEntry.stable_id)).all()
        config["catalog"] = {entry.stable_id: {"name": entry.name, "category": entry.category,
            "course_scope": entry.course_scope, "description": entry.description} for entry in entries}
        config["catalog_version"] = catalog.version_key
        config["catalog_id"] = str(catalog.id)
        config["catalog_hash"] = catalog.content_hash
    else:
        config["catalog"] = None
    return config


def has_saved_ai_solution(db, question):
    # 原卷与人工正文由 supplement_solution 单独保护。即使正文已被占用，正式卡也可能有独立答案。
    provenance = question_content_provenance(question)
    if any(provenance.get(key, {}).get("source") == "ai_generated" for key in ("answer", "solution")):
        return True
    record = db.get(QuestionProcessingResult, question.id)
    if not record:
        return False
    saved = db.get(QuestionProcessingRun, record.run_id)
    card = saved.result if saved and saved.result else {}
    return bool(card.get("final_answer") or card.get("steps"))


def enqueue_sync(
    db,
    question,
    *,
    idempotency_key,
    requested_by=None,
    automatic: bool = False,
    mode="full",
    solution_thinking_level=None,
    preview=False,
):
    """调用者先锁题目；发布的新题尚无竞争。同事务持久化，不接触 broker。"""
    if not is_math_subject(getattr(question, "subject", None)):
        if automatic:
            return None
        raise BusinessError(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            f"{subject_zh_name(getattr(question, 'subject', None))}题目暂不支持数学初加工与 AI 解答生成",
            {"subject": question.subject},
        )
    if preview and (mode != "solution" or requested_by is None or automatic):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "仅手动生成解答可预览")

    def check_options(run):
        frozen = run.config_snapshot or {}
        if ("preview_version" in frozen) != preview or (
            preview and (run.requested_by != requested_by or frozen["preview_version"] != question.version)
        ):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "已有任务与本次预览请求不一致，请刷新后重试")
        if frozen.get("mode", "full") != mode or frozen.get("solution_thinking_level") != solution_thinking_level:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "已有任务的处理模式或思考强度不同，请刷新后重试")

    config = freeze_config_sync(db, question, mode=mode, solution_thinking_level=solution_thinking_level) if automatic else None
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
        check_options(previous)
        return previous
    active = db.scalar(select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question.id,
                                                         QuestionProcessingRun.status.in_(ACTIVE)))
    if active:
        if active.input_hash != input_hash:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "活跃任务属于旧输入，请刷新后重新分析")
        check_options(active)
        db.add(QuestionProcessingIdempotencyKey(idempotency_key=idempotency_key, run_id=active.id))
        db.flush()
        return active
    if not preview and (automatic or requested_by is not None):
        # 在题目锁和幂等重放检查之后判断，避免两个页面先后把同一道题当成首次生成。
        if has_saved_ai_solution(db, question):
            if automatic:
                return None
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "本题已有 AI 解答，请在题目详情中预览新解答后再选择是否保存")
        if db.scalar(select(QuestionProcessingRun.id).where(
            QuestionProcessingRun.question_id == question.id, QuestionProcessingRun.status == AWAITING_DECISION,
        ).limit(1)):
            if automatic:
                return None
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "本题已有未处理的解答预览，请先处理预览")
    from app.services.metadata.jobs import ACTIVE_RUN_STATUSES as METADATA_ACTIVE_RUN_STATUSES
    if db.scalar(select(QuestionMetadataRun.id).where(
        QuestionMetadataRun.question_id == question.id,
        QuestionMetadataRun.status.in_(METADATA_ACTIVE_RUN_STATUSES),
    ).limit(1)):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "正在分析知识点与难度，请等待任务完成")
    if config is None:
        config = freeze_config_sync(db, question, mode=mode, solution_thinking_level=solution_thinking_level)
    if preview:
        config["preview_version"] = question.version
    # 只有真正创建新任务才替代旧候选。请求重放或合并活跃任务不会清理任何结果。
    db.execute(supersede_previews(question.id, requested_by=requested_by if preview else None))
    # 同题任务已在题目锁内串行，使用取锁后的时间，避免排队事务的开始时间颠倒任务顺序。
    run = QuestionProcessingRun(id=uuid.uuid4(), question_id=question.id, idempotency_key=idempotency_key,
        trace_id=get_trace_id() or new_trace_id(), input_hash=input_hash, input_snapshot=payload,
        config_snapshot=config, status="queued", generation=0, attempts=0, requested_by=requested_by,
        created_at=func.clock_timestamp())
    db.add(run)
    db.flush()
    db.add(QuestionProcessingIdempotencyKey(idempotency_key=idempotency_key, run_id=run.id))
    if not preview:
        projection = db.get(QuestionProcessingResult, question.id)
        if projection:
            projection.valid = False
    db.flush()
    return run


def enqueue_on_publish_sync(db, question):
    if not is_math_subject(getattr(question, "subject", None)):
        return None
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


def published_run():
    """普通任务沿用原状态，预览任务仅在明确保存后进入题库和检索列表。"""
    return or_(QuestionProcessingRun.config_snapshot["preview_version"].astext.is_(None),
               QuestionProcessingRun.status == "ready")


def latest_run_query(question_id):
    return (select(QuestionProcessingRun).where(QuestionProcessingRun.question_id == question_id)
            .order_by(QuestionProcessingRun.created_at.desc(), QuestionProcessingRun.id.desc()).limit(1))


def latest_preview_query(question_id, requested_by):
    return latest_run_query(question_id).where(
        QuestionProcessingRun.requested_by == requested_by,
        QuestionProcessingRun.config_snapshot["preview_version"].astext.is_not(None),
        QuestionProcessingRun.status.in_((*ACTIVE, *DECIDABLE)),
    )


def supersede_previews(question_id, *, requested_by=None):
    """题目锁内清理未发布的私有候选，保留任务和幂等键，绝不重写已保存的解答。"""
    statement = update(QuestionProcessingRun).where(
        QuestionProcessingRun.question_id == question_id,
        QuestionProcessingRun.config_snapshot["preview_version"].astext.is_not(None),
        QuestionProcessingRun.status.in_(DECIDABLE),
    )
    if requested_by is not None:
        statement = statement.where(QuestionProcessingRun.requested_by == requested_by)
    return statement.values(status="superseded", result=None).execution_options(synchronize_session="fetch")


def run_view(run):
    if run is None:
        return None
    config = run.config_snapshot or {}
    model = config.get("model")
    parameters = (model or {}).get("parameters") or {}
    status, result = run.status, run.result
    if status == AWAITING_DECISION:
        result = SolutionPreview.model_validate(result).card.model_dump(mode="json", exclude_unset=True)
        status = "needs_review" if needs_review(result) else "ready"
    return {"id": str(run.id), "status": status, "input_hash": run.input_hash,
            "mode": config.get("mode", "full"),
            "created_at": run.created_at, "started_at": run.started_at, "finished_at": run.finished_at,
            "attempts": run.attempts, "error_code": run.error_code, "error_message": run.error_message,
            "protocol_version": config.get("protocol_version"), "catalog_version": config.get("catalog_version"),
            "model": {**{key: model.get(key) for key in ("model_name", "config_version", "process_policy_version")},
                      **{key: parameters.get(key) for key in ("timeout_seconds", "thinking_level")}}
                     if model else None, "result": result}


async def detail(db, question, *, run=None, requested_by=None):
    payload = await db.run_sync(lambda sync: snapshot_sync(sync, question))
    current_hash = canonical_hash(payload)
    projection = await db.get(QuestionProcessingResult, question.id)
    preview_run = None
    if run is None or "preview_version" in run.config_snapshot:
        run = await db.scalar(latest_run_query(question.id).where(published_run()).execution_options(populate_existing=True))
        candidate = await db.scalar(latest_preview_query(question.id, requested_by).execution_options(
            populate_existing=True,
        )) if requested_by is not None else None
        if candidate is not None:
            preview_run = run_view(candidate)
            if candidate.status not in ACTIVE and (
                candidate.input_hash != current_hash or candidate.config_snapshot["preview_version"] != question.version
            ):
                preview_run.update(status="stale", result=None, error_message="题目已更新，请重新生成")
            elif candidate.status == AWAITING_DECISION:
                metadata = await db.run_sync(latest_metadata, question.id)
                if (str(metadata.id) if metadata else None) != candidate.config_snapshot["prior_metadata_run_id"]:
                    preview_run.update(status="stale", result=None, error_message="知识点或难度已更新，请重新生成")
    elif projection and projection.run_id != run.id:
        # POST 重放历史幂等键时，不能展示另一代任务的索引。
        projection = None
    state = "pending" if run is None else run.status
    if run and run.input_hash != current_hash:
        state = "stale"
    if projection and not projection.valid and state in ("ready", "needs_review"):
        state = "stale"
    index_status, index_error = "unavailable", projection.index_error if projection else None
    if projection is None and index_error is None and not is_math_subject(getattr(question, "subject", None)):
        index_error = f"{subject_zh_name(getattr(question, 'subject', None))}题目暂不支持数学初加工与独立检索索引"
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
            "requires_preview": await db.run_sync(has_saved_ai_solution, question),
            "status": state, "run": run_view(run), "preview_run": preview_run,
            "index_status": index_status, "index_error": index_error,
            "settings_url": "/settings/models"}
