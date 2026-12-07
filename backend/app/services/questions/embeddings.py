"""题目向量快照、存储与正式题相似检索。"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable, Mapping, Sequence
import uuid

from sqlalchemy import String, cast, or_, select, text, update
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.clients.embedding import (
    EMBEDDING_DIMENSION,
    EMBEDDING_ENCODING_FORMAT,
    EmbeddingClientConfig,
    EmbeddingError,
)
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.models import (
    EmbeddingRefreshFailure,
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.questions.embedding_text import (
    build_embedding_text,
    embedding_content_hash,
)
from app.services.secrets import (
    ModelSecretConfigurationError,
    ModelSecretDecryptionError,
    decrypt_secret_with_rotation,
)

from app.utils.tracing import get_trace_id, new_trace_id, normalize_trace_id, trace_context

MAX_SIMILAR_QUESTIONS = 20
TRUSTED_EMBEDDING_NAMESPACE = "trusted"
QUARANTINED_EMBEDDING_NAMESPACE = "quarantined"
EMBEDDING_NAMESPACE_QUARANTINED = "EMBEDDING_NAMESPACE_QUARANTINED"
_ACTIVE_EMBEDDING_IMPORT_STATUSES = (ImportJobStatus.queued, ImportJobStatus.running)


@dataclass(frozen=True)
class _CandidateEmbeddingWritebackGuard:
    """出站向量调用前冻结的写回依据：父任务代次、绑定快照与候选内容。"""

    job_id: uuid.UUID
    retry_count: int
    binding_snapshot: dict[str, object]
    content_hash: str
    content_fingerprint: str


def _import_job_embedding_in_progress(job: ImportJob | None) -> bool:
    """所属导入任务仍在执行（或向量阶段运行中）时，单题补偿不得与批量向量阶段抢写。"""
    if job is None:
        return False
    if job.status in _ACTIVE_EMBEDDING_IMPORT_STATUSES:
        return True
    stage_state = (job.stage_states or {}).get("embedding")
    if not isinstance(stage_state, Mapping):
        return False
    if stage_state.get("status") == "running":
        return True
    return _lease_active(stage_state.get("attempt_expires_at"))


def _lease_active(value: object) -> bool:
    """判断向量阶段活跃租约是否仍未过期；无法解析的租约按已过期处理。"""
    if not isinstance(value, str) or not value:
        return False
    try:
        expires_at = datetime.fromisoformat(value)
    except ValueError:
        return False
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at > datetime.now(timezone.utc)


def _candidate_embedding_writeback_is_stale(
    guard: _CandidateEmbeddingWritebackGuard,
    *,
    job: ImportJob | None,
    candidate: QuestionCandidate | None,
    has_current_embedding: bool,
) -> bool:
    """写回前复核：父任务重新活跃/换代/换绑定、候选内容变化或已有目标向量都算过期。

    任一条件成立时，本次出站调用拿到的向量必须整体丢弃，既不写
    ``QuestionEmbedding``，也不覆写候选的 ``embedding_status``。
    """
    if candidate is None or job is None:
        return True
    if candidate.import_job_id != guard.job_id or job.id != guard.job_id:
        return True
    if _import_job_embedding_in_progress(job):
        return True
    if int(job.retry_count or 0) != guard.retry_count:
        return True
    if (job.stage_inputs or {}).get("embedding_binding_snapshot") != guard.binding_snapshot:
        return True
    if candidate.content_fingerprint != guard.content_fingerprint:
        return True
    if embedding_content_hash(_candidate_content(candidate)) != guard.content_hash:
        return True
    return has_current_embedding


class EmbeddingRepositoryError(RuntimeError):
    """向量仓库操作失败异常，携带错误码、是否可重试与刷新作用域。"""
    def __init__(
        self,
        message: str,
        *,
        code: str = "EMBEDDING_REPOSITORY_ERROR",
        retryable: bool = False,
        scope: "EmbeddingRefreshScope | None" = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        self.scope = scope
        self.trace_id = get_trace_id()


@dataclass(frozen=True)
class EmbeddingRefreshScope:
    """一次向量刷新的作用域：绑定、版本、内容指纹与唯一归属对象。"""
    binding_id: uuid.UUID
    provider_revision_id: uuid.UUID
    embedding_version: str
    content_fingerprint: str
    question_id: uuid.UUID | None = None
    candidate_id: uuid.UUID | None = None
    # Observability only: never changes the fingerprint/equality used for failures.
    trace_id: str | None = field(default=None, compare=False)

    def __post_init__(self) -> None:
        if (self.question_id is None) == (self.candidate_id is None):
            raise ValueError("embedding refresh scope must have exactly one owner")


@dataclass(frozen=True)
class EmbeddingBindingSnapshot:
    """冻结的向量绑定配置快照：模型、维度与批处理参数。"""
    binding_id: uuid.UUID
    binding_config_version: int
    provider_revision_id: uuid.UUID
    provider_revision_version: int
    model_name: str
    embedding_version: str
    api_path: str
    max_input_tokens: int
    batch_token_budget: int
    batch_size: int
    max_concurrency: int
    timeout_seconds: int
    max_attempts: int

    @classmethod
    def from_models(
        cls,
        binding: ModelBinding,
        provider_revision: ModelProviderRevision,
    ) -> "EmbeddingBindingSnapshot":
        """由绑定与提供方版本记录构建向量快照，并校验参数范围。"""
        if binding.embedding_namespace_state != TRUSTED_EMBEDDING_NAMESPACE:
            raise EmbeddingRepositoryError(
                "embedding namespace is quarantined; reprocess after repair completes",
                code=EMBEDDING_NAMESPACE_QUARANTINED,
                retryable=False,
            )
        parameters = dict(binding.parameters or {})
        batch_size = _parameter_int(parameters, "batch_size", default=64)
        max_concurrency = _parameter_int(parameters, "max_concurrency", default=1)
        timeout_seconds = _parameter_int(parameters, "timeout_seconds", default=60)
        max_attempts = _parameter_int(parameters, "max_attempts", default=3)
        max_input_tokens = _parameter_int(
            parameters,
            "max_input_tokens",
            default=8192,
        )
        batch_token_budget = _parameter_int(
            parameters,
            "batch_token_budget",
            default=16384,
        )
        api_path = parameters.get("api_path", "/embeddings")
        if (
            binding.purpose != QUESTION_EMBEDDING_PURPOSE
            or parameters.get("dimension") != EMBEDDING_DIMENSION
            or parameters.get("encoding_format") != EMBEDDING_ENCODING_FORMAT
            or not isinstance(parameters.get("vector_text_version"), str)
            or not isinstance(api_path, str)
            or not api_path.startswith("/")
            or api_path.startswith("//")
            or not isinstance(binding.embedding_version, str)
            or not binding.embedding_version
            or not 1 <= batch_size <= 64
            or not 1 <= max_concurrency <= 8
            or not 1 <= timeout_seconds <= 300
            or not 1 <= max_attempts <= 5
            or not 256 <= max_input_tokens <= 32768
            or not 256 <= batch_token_budget <= 131072
            or batch_token_budget < max_input_tokens
        ):
            raise EmbeddingRepositoryError(
                "invalid active embedding binding",
                code="EMBEDDING_BINDING_INVALID",
                retryable=False,
            )
        return cls(
            binding_id=binding.id,
            binding_config_version=binding.config_version,
            provider_revision_id=provider_revision.id,
            provider_revision_version=provider_revision.provider_version,
            model_name=binding.model_name,
            embedding_version=binding.embedding_version,
            api_path=api_path,
            max_input_tokens=max_input_tokens,
            batch_token_budget=batch_token_budget,
            batch_size=batch_size,
            max_concurrency=max_concurrency,
            timeout_seconds=timeout_seconds,
            max_attempts=max_attempts,
        )

    def to_stage_state(self) -> dict[str, object]:
        """把向量快照序列化为阶段状态字典。"""
        return {
            "binding_id": str(self.binding_id),
            "binding_config_version": self.binding_config_version,
            "provider_revision_id": str(self.provider_revision_id),
            "provider_revision_version": self.provider_revision_version,
            "model_name": self.model_name,
            "embedding_version": self.embedding_version,
            "api_path": self.api_path,
            "max_input_tokens": self.max_input_tokens,
            "batch_token_budget": self.batch_token_budget,
            "batch_size": self.batch_size,
            "max_concurrency": self.max_concurrency,
            "timeout_seconds": self.timeout_seconds,
            "max_attempts": self.max_attempts,
        }

    @classmethod
    def from_stage_state(
        cls, state: Mapping[str, object]
    ) -> "EmbeddingBindingSnapshot":
        """从阶段状态字典还原向量快照并校验参数范围。"""
        try:
            snapshot = cls(
                binding_id=_snapshot_uuid(state, "binding_id"),
                binding_config_version=_snapshot_int(state, "binding_config_version"),
                provider_revision_id=_snapshot_uuid(state, "provider_revision_id"),
                provider_revision_version=_snapshot_int(
                    state, "provider_revision_version"
                ),
                model_name=_snapshot_string(state, "model_name"),
                embedding_version=_snapshot_string(state, "embedding_version"),
                api_path=_snapshot_string(state, "api_path"),
                max_input_tokens=_snapshot_int(state, "max_input_tokens"),
                batch_token_budget=_snapshot_int(state, "batch_token_budget"),
                batch_size=_snapshot_int(state, "batch_size", default=64),
                max_concurrency=_snapshot_int(state, "max_concurrency", default=1),
                timeout_seconds=_snapshot_int(state, "timeout_seconds", default=60),
                max_attempts=_snapshot_int(state, "max_attempts", default=3),
            )
        except EmbeddingRepositoryError:
            raise
        if (
            not snapshot.model_name.strip()
            or not snapshot.embedding_version
            or not snapshot.api_path.startswith("/")
            or snapshot.max_input_tokens <= 0
            or snapshot.batch_token_budget < snapshot.max_input_tokens
            or not 1 <= snapshot.batch_size <= 64
            or not 1 <= snapshot.max_concurrency <= 8
            or not 1 <= snapshot.timeout_seconds <= 300
            or not 1 <= snapshot.max_attempts <= 5
        ):
            raise _snapshot_error()
        return snapshot


@dataclass(frozen=True)
class ResolvedEmbeddingBinding:
    """解析后的向量绑定：冻结快照与向量客户端配置。"""
    snapshot: EmbeddingBindingSnapshot
    client_config: EmbeddingClientConfig


@dataclass(frozen=True)
class SimilarQuestion:
    """一条相似题目结果：题目 ID、向量版本与余弦距离。"""
    question_id: uuid.UUID
    embedding_version: str
    distance: float


def active_embedding_snapshot(
    db: Session, *, for_update: bool = False
) -> EmbeddingBindingSnapshot:
    """读取当前启用中的向量绑定快照，缺失或不可用时抛错。"""
    statement = select(ModelBinding).where(
        ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
        ModelBinding.status == ModelBindingStatus.active,
    )
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    binding = db.scalar(statement)
    if binding is None or not binding.is_enabled:
        raise EmbeddingRepositoryError(
            "active embedding binding is unavailable",
            code="EMBEDDING_BINDING_UNAVAILABLE",
            retryable=True,
        )
    statement = select(ModelProvider).where(ModelProvider.id == binding.provider_id)
    if for_update:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    provider = db.scalar(statement)
    if provider is None or not provider.is_enabled:
        raise EmbeddingRepositoryError(
            "embedding provider is unavailable",
            code="EMBEDDING_PROVIDER_UNAVAILABLE",
            retryable=True,
        )
    revision = db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None:
        raise EmbeddingRepositoryError(
            "embedding provider revision is unavailable",
            code="EMBEDDING_PROVIDER_REVISION_UNAVAILABLE",
            retryable=False,
        )
    configured = db.scalar(
        select(ModelProviderModel.is_configured).where(
            ModelProviderModel.provider_id == provider.id,
            ModelProviderModel.model_id == binding.model_name,
        )
    )
    # 无清单的旧绑定保持兼容；显式移除的模型不能拼接当前连接发起新请求。
    if configured is False:
        raise EmbeddingRepositoryError(
            "active embedding model is no longer configured",
            code="EMBEDDING_MODEL_UNAVAILABLE",
            retryable=False,
        )
    return EmbeddingBindingSnapshot.from_models(binding, revision)


def mark_embedding_content_changed(entity) -> str:
    """在内容变更的原业务事务内赋新 trace；不 flush/commit。"""
    trace_id = get_trace_id() or new_trace_id()
    entity.embedding_trace_id = trace_id
    return trace_id


def embedding_trace_id(entity) -> str:
    """只读实体权威 trace，旧值回退稳定 ID；不使 ORM 对象变脏。"""
    return normalize_trace_id(getattr(entity, "embedding_trace_id", None)) or uuid.UUID(str(entity.id)).hex


def ensure_embedding_trace(entity) -> str:
    """在已有业务变更事务中补旧值；不继承补偿任务上下文。"""
    trace_id = embedding_trace_id(entity)
    entity.embedding_trace_id = trace_id
    return trace_id


def _persist_embedding_trace(db: Session, entity, *, trace_id: str | None = None) -> str:
    """锁内只补追踪列，保留审核版本/updated_at；由调用方原事务提交。"""
    previous = getattr(entity, "embedding_trace_id", None)
    resolved = normalize_trace_id(trace_id) or ensure_embedding_trace(entity)
    entity.embedding_trace_id = resolved
    if previous != resolved:
        model = type(entity)
        table = model.__table__
        # Core UPDATE bypasses version_id_col and explicitly preserves onupdate.
        # Clear the ORM dirty flag first so autoflush cannot increment version.
        set_committed_value(entity, "embedding_trace_id", resolved)
        db.execute(
            update(table)
            .where(table.c.id == entity.id)
            .values(embedding_trace_id=resolved, updated_at=table.c.updated_at)
        )
    return resolved


def load_embedding_refresh_trace(
    db: Session, entity_id: uuid.UUID, *, candidate: bool = False
) -> str | None:
    """投递/执行前锁内恢复权威 trace；只提交历史缺值的追踪列。"""
    model = QuestionCandidate if candidate else Question
    entity = db.scalar(
        select(model).where(model.id == entity_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if entity is None:
        db.rollback()
        return None
    previous = getattr(entity, "embedding_trace_id", None)
    trace_id = _persist_embedding_trace(db, entity)
    if previous != trace_id:
        db.commit()
    else:
        db.rollback()
    return trace_id


def refresh_question_embedding(
    db: Session,
    question_id: uuid.UUID,
    *,
    embed: Callable[[str, EmbeddingBindingSnapshot], list[float]],
) -> bool:
    """为正式题重新生成向量并在成功后提交，内容未变时返回 False。"""
    question = db.scalar(
        select(Question).where(Question.id == question_id).with_for_update()
        .execution_options(populate_existing=True)
    )
    if question is None:
        return False
    trace_id = _persist_embedding_trace(db, question)
    with trace_context(trace_id, stage="embedding_refresh"):
        snapshot = active_embedding_snapshot(db)
        content = _question_content(question)
        content_hash = embedding_content_hash(content)
        scope = EmbeddingRefreshScope(
            question_id=question.id,
            binding_id=snapshot.binding_id,
            provider_revision_id=snapshot.provider_revision_id,
            embedding_version=snapshot.embedding_version,
            content_fingerprint=question.content_fingerprint,
            trace_id=embedding_trace_id(question),
        )
        existing = db.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.question_id == question.id,
                QuestionEmbedding.embedding_version == snapshot.embedding_version,
                QuestionEmbedding.content_hash == content_hash,
            )
        )
        if existing is not None:
            resolved = _resolve_embedding_failure(db, scope)
            if resolved:
                db.commit()
            else:
                db.rollback()
            return False
        try:
            vector = embed(build_embedding_text(content), snapshot)
            _validate_vector(vector)
        except EmbeddingError as exc:
            raise EmbeddingRepositoryError(
                str(exc),
                code=exc.code,
                retryable=exc.retryable,
                scope=scope,
            ) from exc
        except EmbeddingRepositoryError as exc:
            raise EmbeddingRepositoryError(
                str(exc),
                code=exc.code,
                retryable=exc.retryable,
                scope=exc.scope or scope,
            ) from exc
        _assert_embedding_snapshot_binding(db, snapshot, for_update=True)
        statement = insert(QuestionEmbedding).values(
            question_id=question.id,
            embedding_model=snapshot.model_name,
            embedding_dimension=EMBEDDING_DIMENSION,
            output_dtype=EMBEDDING_ENCODING_FORMAT,
            embedding_version=snapshot.embedding_version,
            content_hash=content_hash,
            embedding=vector,
        )
        db.execute(
            statement.on_conflict_do_update(
                index_elements=["question_id", "embedding_version"],
                index_where=QuestionEmbedding.question_id.is_not(None),
                set_={
                    "embedding_model": statement.excluded.embedding_model,
                    "embedding_dimension": statement.excluded.embedding_dimension,
                    "output_dtype": statement.excluded.output_dtype,
                    "content_hash": statement.excluded.content_hash,
                    "embedding": statement.excluded.embedding,
                },
            )
        )
        _resolve_embedding_failure(db, scope)
        db.commit()
        return True


def refresh_candidate_embedding(
    db: Session,
    candidate_id: uuid.UUID,
    *,
    embed: Callable[[str, EmbeddingBindingSnapshot], list[float]],
) -> bool:
    """为候选题重新生成向量并写入，内容未变时返回 False。"""
    candidate = db.scalar(
        select(QuestionCandidate)
        .where(QuestionCandidate.id == candidate_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if candidate is None:
        return False
    trace_id = _persist_embedding_trace(db, candidate)
    with trace_context(trace_id, stage="embedding_refresh"):
        job = db.scalar(
            select(ImportJob)
            .where(ImportJob.id == candidate.import_job_id)
            .execution_options(populate_existing=True)
        )
        if _import_job_embedding_in_progress(job):
            db.rollback()
            return False
        raw_snapshot = (
            (job.stage_inputs or {}).get("embedding_binding_snapshot") if job else None
        )
        if not isinstance(raw_snapshot, Mapping):
            raise EmbeddingRepositoryError("candidate embedding snapshot is unavailable")
        assert job is not None
        snapshot = EmbeddingBindingSnapshot.from_stage_state(raw_snapshot)
        _assert_embedding_snapshot_binding(db, snapshot)
        scope = EmbeddingRefreshScope(
            candidate_id=candidate.id,
            binding_id=snapshot.binding_id,
            provider_revision_id=snapshot.provider_revision_id,
            embedding_version=snapshot.embedding_version,
            content_fingerprint=candidate.content_fingerprint,
            trace_id=embedding_trace_id(candidate),
        )
        content = _candidate_content(candidate)
        content_hash = embedding_content_hash(content)
        guard = _CandidateEmbeddingWritebackGuard(
            job_id=job.id,
            retry_count=int(job.retry_count or 0),
            binding_snapshot=dict(raw_snapshot),
            content_hash=content_hash,
            content_fingerprint=candidate.content_fingerprint,
        )
        existing = db.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id == candidate.id,
                QuestionEmbedding.embedding_version == snapshot.embedding_version,
                QuestionEmbedding.content_hash == content_hash,
            )
        )
        if existing is not None:
            candidate.embedding_status = "succeeded"
            _resolve_embedding_failure(db, scope)
            db.commit()
            return False
        try:
            vector = embed(build_embedding_text(content), snapshot)
            _validate_vector(vector)
        except EmbeddingError as exc:
            raise EmbeddingRepositoryError(
                str(exc),
                code=exc.code,
                retryable=exc.retryable,
                scope=scope,
            ) from exc
        except EmbeddingRepositoryError as exc:
            raise EmbeddingRepositoryError(
                str(exc),
                code=exc.code,
                retryable=exc.retryable,
                scope=exc.scope or scope,
            ) from exc
        # 出站调用期间不持有候选行锁：先结束预检事务，再按 job -> candidate 的
        # 规范锁序重新加锁复核。批量向量阶段若已接手（重新排队、进入 embedding
        # 阶段、换代或换绑定），或候选内容/已有向量发生变化，本次结果整体作废。
        db.rollback()
        with trace_context(trace_id, stage="embedding_refresh_writeback"):
            locked_job = db.scalar(
                select(ImportJob)
                .where(ImportJob.id == guard.job_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            locked_candidate = db.scalar(
                select(QuestionCandidate)
                .where(QuestionCandidate.id == candidate_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            current = db.scalar(
                select(QuestionEmbedding).where(
                    QuestionEmbedding.candidate_id == candidate_id,
                    QuestionEmbedding.embedding_version == snapshot.embedding_version,
                    QuestionEmbedding.content_hash == guard.content_hash,
                )
            )
            if _candidate_embedding_writeback_is_stale(
                guard,
                job=locked_job,
                candidate=locked_candidate,
                has_current_embedding=current is not None,
            ):
                db.rollback()
                return False
            assert locked_candidate is not None
            _persist_embedding_trace(db, locked_candidate, trace_id=trace_id)
            _assert_embedding_snapshot_binding(db, snapshot, for_update=True)
            upsert_candidate_embeddings(db, [locked_candidate], [vector], snapshot)
            locked_candidate.embedding_status = "succeeded"
            _resolve_embedding_failure(db, scope)
            db.commit()
            return True


def question_embedding_refresh_scope(
    db: Session,
    question_id: uuid.UUID,
) -> EmbeddingRefreshScope | None:
    """返回正式题的向量刷新作用域，题目不存在时返回 None。"""
    question = db.get(Question, question_id)
    if question is None:
        return None
    try:
        snapshot = active_embedding_snapshot(db)
    except EmbeddingRepositoryError as exc:
        binding = db.scalar(
            select(ModelBinding).where(
                ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
                ModelBinding.status == ModelBindingStatus.active,
            )
        )
        provider = db.get(ModelProvider, binding.provider_id) if binding else None
        revision = (
            db.scalar(
                select(ModelProviderRevision).where(
                    ModelProviderRevision.provider_id == provider.id,
                    ModelProviderRevision.provider_version == provider.version,
                )
            )
            if provider is not None
            else None
        )
        scope = (
            EmbeddingRefreshScope(
                question_id=question.id,
                binding_id=binding.id,
                provider_revision_id=revision.id,
                embedding_version=binding.embedding_version,
                content_fingerprint=question.content_fingerprint,
                trace_id=embedding_trace_id(question),
            )
            if binding is not None
            and revision is not None
            and isinstance(binding.embedding_version, str)
            and binding.embedding_version
            else None
        )
        raise EmbeddingRepositoryError(
            str(exc),
            code=exc.code,
            retryable=exc.retryable,
            scope=scope,
        ) from exc
    return EmbeddingRefreshScope(
        question_id=question.id,
        binding_id=snapshot.binding_id,
        provider_revision_id=snapshot.provider_revision_id,
        embedding_version=snapshot.embedding_version,
        content_fingerprint=question.content_fingerprint,
        trace_id=embedding_trace_id(question),
    )


def candidate_embedding_refresh_scope(
    db: Session,
    candidate_id: uuid.UUID,
) -> EmbeddingRefreshScope | None:
    """返回候选题的向量刷新作用域，候选不存在时返回 None。"""
    candidate = db.get(QuestionCandidate, candidate_id)
    if candidate is None:
        return None
    job = db.get(ImportJob, candidate.import_job_id)
    raw_snapshot = (
        (job.stage_inputs or {}).get("embedding_binding_snapshot") if job else None
    )
    if not isinstance(raw_snapshot, Mapping):
        raise EmbeddingRepositoryError(
            "candidate embedding snapshot is unavailable",
            code="EMBEDDING_SNAPSHOT_UNAVAILABLE",
            retryable=False,
        )
    try:
        snapshot = EmbeddingBindingSnapshot.from_stage_state(raw_snapshot)
    except EmbeddingRepositoryError as exc:
        raise EmbeddingRepositoryError(
            str(exc),
            code=exc.code,
            retryable=exc.retryable,
            scope=_candidate_scope_from_raw_snapshot(candidate, raw_snapshot),
        ) from exc
    return EmbeddingRefreshScope(
        candidate_id=candidate.id,
        binding_id=snapshot.binding_id,
        provider_revision_id=snapshot.provider_revision_id,
        embedding_version=snapshot.embedding_version,
        content_fingerprint=candidate.content_fingerprint,
        trace_id=embedding_trace_id(candidate),
    )


def _candidate_scope_from_raw_snapshot(
    candidate: QuestionCandidate,
    raw_snapshot: Mapping[str, object],
) -> EmbeddingRefreshScope | None:
    try:
        binding_id = uuid.UUID(str(raw_snapshot["binding_id"]))
        provider_revision_id = uuid.UUID(str(raw_snapshot["provider_revision_id"]))
        embedding_version = raw_snapshot["embedding_version"]
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if not isinstance(embedding_version, str) or not embedding_version:
        return None
    return EmbeddingRefreshScope(
        candidate_id=candidate.id,
        binding_id=binding_id,
        provider_revision_id=provider_revision_id,
        embedding_version=embedding_version,
        content_fingerprint=candidate.content_fingerprint,
        trace_id=embedding_trace_id(candidate),
    )


def record_embedding_refresh_failure(
    db: Session,
    scope: EmbeddingRefreshScope,
    *,
    error_code: str,
    error_detail: str,
) -> EmbeddingRefreshFailure | None:
    """记录向量刷新失败信息，内容已变化或无需记录时返回 None。"""
    owner = _lock_refresh_owner(db, scope)
    if owner is None or owner.content_fingerprint != scope.content_fingerprint:
        db.rollback()
        return None
    trace_id = _persist_embedding_trace(db, owner)
    with trace_context(trace_id, stage="embedding_refresh"):
        content = (
            _question_content(owner)
            if scope.question_id is not None
            else _candidate_content(owner)
        )
        content_hash = embedding_content_hash(content)
        current_embedding = db.scalar(
            select(QuestionEmbedding.id).where(
                (
                    QuestionEmbedding.question_id == scope.question_id
                    if scope.question_id is not None
                    else QuestionEmbedding.candidate_id == scope.candidate_id
                ),
                QuestionEmbedding.embedding_version == scope.embedding_version,
                QuestionEmbedding.content_hash == content_hash,
            )
        )
        if current_embedding is not None:
            resolved = _resolve_embedding_failure(db, scope)
            if resolved:
                db.commit()
            else:
                db.rollback()
            return None
        now = datetime.now(timezone.utc)
        values = {
            "question_id": scope.question_id,
            "candidate_id": scope.candidate_id,
            "binding_id": scope.binding_id,
            "provider_revision_id": scope.provider_revision_id,
            "content_fingerprint": scope.content_fingerprint,
            "embedding_version": scope.embedding_version,
            "error_code": error_code[:64],
            "error_detail": error_detail,
            "failed_at": now,
        }
        statement = insert(EmbeddingRefreshFailure).values(**values)
        updates = {
            "embedding_version": statement.excluded.embedding_version,
            "error_code": statement.excluded.error_code,
            "error_detail": statement.excluded.error_detail,
            "failed_at": statement.excluded.failed_at,
        }
        if scope.question_id is not None:
            statement = statement.on_conflict_do_update(
                index_elements=[
                    "question_id",
                    "binding_id",
                    "provider_revision_id",
                    "content_fingerprint",
                    "embedding_version",
                ],
                index_where=text("question_id IS NOT NULL AND resolved_at IS NULL"),
                set_=updates,
            )
        else:
            statement = statement.on_conflict_do_update(
                index_elements=[
                    "candidate_id",
                    "binding_id",
                    "provider_revision_id",
                    "content_fingerprint",
                    "embedding_version",
                ],
                index_where=text("candidate_id IS NOT NULL AND resolved_at IS NULL"),
                set_=updates,
            )
        failure = db.scalar(
            statement.returning(EmbeddingRefreshFailure).execution_options(
                populate_existing=True
            )
        )
        db.commit()
        if failure is None:
            raise EmbeddingRepositoryError(
                "embedding refresh failure could not be persisted",
                code="EMBEDDING_FAILURE_PERSISTENCE_ERROR",
                retryable=True,
            )
        return failure


def _lock_refresh_owner(
    db: Session,
    scope: EmbeddingRefreshScope,
) -> Question | QuestionCandidate | None:
    owner_model = Question if scope.question_id is not None else QuestionCandidate
    owner_id = scope.question_id or scope.candidate_id
    statement = (
        select(owner_model)
        .where(owner_model.id == owner_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return db.scalar(statement)


def _resolve_embedding_failure(
    db: Session,
    scope: EmbeddingRefreshScope,
) -> bool:
    failures = list(
        db.scalars(
            select(EmbeddingRefreshFailure)
            .where(
                *_failure_scope_conditions(scope),
                EmbeddingRefreshFailure.resolved_at.is_(None),
            )
            .with_for_update()
        ).all()
    )
    if not failures:
        return False
    resolved_at = datetime.now(timezone.utc)
    for failure in failures:
        failure.resolved_at = resolved_at
    return True


def _failure_scope_conditions(scope: EmbeddingRefreshScope):
    owner_condition = (
        EmbeddingRefreshFailure.question_id == scope.question_id
        if scope.question_id is not None
        else EmbeddingRefreshFailure.candidate_id == scope.candidate_id
    )
    return (
        owner_condition,
        EmbeddingRefreshFailure.binding_id == scope.binding_id,
        EmbeddingRefreshFailure.provider_revision_id == scope.provider_revision_id,
        EmbeddingRefreshFailure.content_fingerprint == scope.content_fingerprint,
        EmbeddingRefreshFailure.embedding_version == scope.embedding_version,
    )


def stale_embedding_ids(
    db: Session,
    *,
    limit: int = 100,
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """列出需要重建向量的正式题与候选题 ID（按当前绑定与版本判定）。"""
    binding = db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    question_ids: list[uuid.UUID] = []
    if (
        binding is not None
        and binding.embedding_namespace_state == TRUSTED_EMBEDDING_NAMESPACE
    ):
        provider = db.get(ModelProvider, binding.provider_id)
        provider_revision = (
            db.scalar(
                select(ModelProviderRevision).where(
                    ModelProviderRevision.provider_id == provider.id,
                    ModelProviderRevision.provider_version == provider.version,
                )
            )
            if provider is not None
            else None
        )
        if provider_revision is not None:
            has_current_embedding = (
                select(QuestionEmbedding.id)
                .where(
                    QuestionEmbedding.question_id == Question.id,
                    QuestionEmbedding.embedding_version == binding.embedding_version,
                )
                .exists()
            )
            has_terminal_question_failure = (
                select(EmbeddingRefreshFailure.id)
                .where(
                    EmbeddingRefreshFailure.question_id == Question.id,
                    EmbeddingRefreshFailure.binding_id == binding.id,
                    EmbeddingRefreshFailure.provider_revision_id
                    == provider_revision.id,
                    EmbeddingRefreshFailure.content_fingerprint
                    == Question.content_fingerprint,
                    EmbeddingRefreshFailure.embedding_version
                    == binding.embedding_version,
                    EmbeddingRefreshFailure.resolved_at.is_(None),
                )
                .exists()
            )
            question_ids = list(
                db.scalars(
                    select(Question.id)
                    .where(~has_current_embedding, ~has_terminal_question_failure)
                    .order_by(Question.id)
                    .limit(limit)
                ).all()
            )

    snapshot_binding_id = ImportJob.stage_inputs["embedding_binding_snapshot"][
        "binding_id"
    ].astext
    snapshot_provider_revision_id = ImportJob.stage_inputs[
        "embedding_binding_snapshot"
    ]["provider_revision_id"].astext
    snapshot_version = ImportJob.stage_inputs["embedding_binding_snapshot"][
        "embedding_version"
    ].astext
    has_trusted_snapshot_binding = (
        select(ModelBinding.id)
        .where(
            cast(ModelBinding.id, String) == snapshot_binding_id,
            ModelBinding.embedding_version == snapshot_version,
            ModelBinding.embedding_namespace_state == TRUSTED_EMBEDDING_NAMESPACE,
        )
        .exists()
    )
    has_terminal_candidate_failure = (
        select(EmbeddingRefreshFailure.id)
        .where(
            EmbeddingRefreshFailure.candidate_id == QuestionCandidate.id,
            cast(EmbeddingRefreshFailure.binding_id, String) == snapshot_binding_id,
            cast(EmbeddingRefreshFailure.provider_revision_id, String)
            == snapshot_provider_revision_id,
            EmbeddingRefreshFailure.content_fingerprint
            == QuestionCandidate.content_fingerprint,
            EmbeddingRefreshFailure.embedding_version == snapshot_version,
            EmbeddingRefreshFailure.resolved_at.is_(None),
        )
        .exists()
    )
    embedding_stage_status = ImportJob.stage_states["embedding"]["status"].astext
    candidate_ids = list(
        db.scalars(
            select(QuestionCandidate.id)
            .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
            .where(
                QuestionCandidate.embedding_status == "stale",
                ImportJob.status.notin_(_ACTIVE_EMBEDDING_IMPORT_STATUSES),
                or_(
                    embedding_stage_status.is_(None),
                    embedding_stage_status != "running",
                ),
                has_trusted_snapshot_binding,
                ~has_terminal_candidate_failure,
            )
            .order_by(QuestionCandidate.id)
            .limit(limit)
        ).all()
    )
    return question_ids, candidate_ids


def resolve_embedding_binding(
    db: Session,
    *,
    saved_snapshot: Mapping[str, object] | None = None,
) -> ResolvedEmbeddingBinding:
    """由已保存快照解析向量绑定，并校验绑定仍与快照一致。"""
    if saved_snapshot is None:
        raise EmbeddingRepositoryError(
            "embedding stage snapshot is required",
            code="EMBEDDING_SNAPSHOT_UNAVAILABLE",
            retryable=False,
        )
    snapshot = EmbeddingBindingSnapshot.from_stage_state(saved_snapshot)
    binding = _assert_embedding_snapshot_binding(db, snapshot, for_update=True)
    return _resolve_embedding_provider(db, snapshot, binding=binding)


def _assert_embedding_snapshot_binding(
    db: Session,
    snapshot: EmbeddingBindingSnapshot,
    *,
    for_update: bool = False,
) -> ModelBinding:
    statement = select(ModelBinding).where(ModelBinding.id == snapshot.binding_id)
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    binding = db.scalar(statement)
    if binding is None:
        raise EmbeddingRepositoryError(
            "embedding binding snapshot is unavailable",
            code="EMBEDDING_SNAPSHOT_UNAVAILABLE",
            retryable=False,
        )
    if (
        binding.embedding_version != snapshot.embedding_version
        or binding.embedding_namespace_state != TRUSTED_EMBEDDING_NAMESPACE
    ):
        if binding.embedding_namespace_state == QUARANTINED_EMBEDDING_NAMESPACE:
            raise EmbeddingRepositoryError(
                "embedding namespace is quarantined; reprocess after repair completes",
                code=EMBEDDING_NAMESPACE_QUARANTINED,
                retryable=False,
            )
        raise EmbeddingRepositoryError(
            "embedding stage snapshot does not match its binding",
            code="EMBEDDING_SNAPSHOT_INVALID",
            retryable=False,
        )
    return binding


def _resolve_embedding_provider(
    db: Session,
    snapshot: EmbeddingBindingSnapshot,
    *,
    binding: ModelBinding,
) -> ResolvedEmbeddingBinding:
    provider = db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
    )
    if provider is None or not provider.is_enabled:
        raise EmbeddingRepositoryError(
            "embedding provider is unavailable",
            code="EMBEDDING_PROVIDER_UNAVAILABLE",
            retryable=True,
        )
    provider_revision = db.scalar(
        select(ModelProviderRevision)
        .where(ModelProviderRevision.id == snapshot.provider_revision_id)
        .with_for_update()
    )
    if (
        provider_revision is None
        or provider_revision.provider_id != provider.id
        or provider_revision.provider_version != snapshot.provider_revision_version
        or not provider_revision.api_key_ciphertext
    ):
        raise EmbeddingRepositoryError(
            "embedding provider revision is unavailable",
            code="EMBEDDING_PROVIDER_REVISION_UNAVAILABLE",
            retryable=False,
        )
    try:
        secret = decrypt_secret_with_rotation(provider_revision.api_key_ciphertext)
    except (
        ModelSecretConfigurationError,
        ModelSecretDecryptionError,
        UnicodeDecodeError,
    ) as exc:
        raise EmbeddingRepositoryError(
            "embedding provider credential is unavailable",
            code="EMBEDDING_CREDENTIAL_UNAVAILABLE",
            retryable=True,
        ) from exc
    if not secret.plaintext.strip():
        raise EmbeddingRepositoryError(
            "embedding provider credential is unavailable",
            code="EMBEDDING_CREDENTIAL_UNAVAILABLE",
            retryable=True,
        )
    return ResolvedEmbeddingBinding(
        snapshot=snapshot,
        client_config=EmbeddingClientConfig(
            api_url=provider_revision.api_base_url,
            api_key=secret.plaintext,
            model_name=snapshot.model_name,
            api_path=snapshot.api_path,
            max_input_tokens=snapshot.max_input_tokens,
            batch_token_budget=snapshot.batch_token_budget,
            batch_size=snapshot.batch_size,
            max_concurrency=snapshot.max_concurrency,
            timeout_seconds=snapshot.timeout_seconds,
            max_attempts=snapshot.max_attempts,
        ),
    )


def upsert_candidate_embeddings(
    db: Session,
    candidates: Sequence[QuestionCandidate],
    vectors: Sequence[list[float]],
    snapshot: EmbeddingBindingSnapshot,
) -> None:
    """批量写入候选向量，按内容摘要与模型去重更新。"""
    if len(candidates) != len(vectors):
        raise EmbeddingRepositoryError("candidate and vector counts do not match")
    _assert_embedding_snapshot_binding(db, snapshot, for_update=True)
    for candidate, vector in zip(candidates, vectors, strict=True):
        if len(vector) != EMBEDDING_DIMENSION:
            raise EmbeddingRepositoryError("embedding vector dimension is invalid")
        content = _candidate_content(candidate)
        values = {
            "candidate_id": candidate.id,
            "embedding_model": snapshot.model_name,
            "embedding_dimension": EMBEDDING_DIMENSION,
            "output_dtype": EMBEDDING_ENCODING_FORMAT,
            "embedding_version": snapshot.embedding_version,
            "content_hash": embedding_content_hash(content),
            "embedding": vector,
        }
        statement = insert(QuestionEmbedding).values(**values)
        db.execute(
            statement.on_conflict_do_update(
                index_elements=["candidate_id", "embedding_version"],
                index_where=QuestionEmbedding.candidate_id.is_not(None),
                set_={
                    "embedding_model": statement.excluded.embedding_model,
                    "embedding_dimension": statement.excluded.embedding_dimension,
                    "output_dtype": statement.excluded.output_dtype,
                    "content_hash": statement.excluded.content_hash,
                    "embedding": statement.excluded.embedding,
                },
            )
        )


def find_similar_questions(
    db: Session,
    candidate_embedding: list[float],
    *,
    embedding_version: str,
    limit: int = MAX_SIMILAR_QUESTIONS,
    skip_namespace_check: bool = False,
) -> list[SimilarQuestion]:
    """按余弦距离检索相似题目，返回题目 ID、向量版本与距离。"""
    if len(candidate_embedding) != EMBEDDING_DIMENSION:
        raise EmbeddingRepositoryError("candidate embedding dimension is invalid")
    if not embedding_version:
        raise EmbeddingRepositoryError("embedding version is required")
    if not skip_namespace_check:
        _assert_embedding_namespace_readable(db, embedding_version)
    effective_limit = min(max(limit, 0), MAX_SIMILAR_QUESTIONS)
    if effective_limit == 0:
        return []
    db.execute(text("SET LOCAL hnsw.iterative_scan = 'strict_order'"))
    distance = QuestionEmbedding.embedding.cosine_distance(candidate_embedding)
    statement = (
        select(
            QuestionEmbedding.question_id,
            QuestionEmbedding.embedding_version,
            distance.label("distance"),
        )
        .where(
            QuestionEmbedding.question_id.is_not(None),
            QuestionEmbedding.embedding_version == embedding_version,
        )
        .order_by(distance, QuestionEmbedding.question_id)
        .limit(effective_limit)
    )
    rows = db.execute(statement).all()
    if len(rows) < effective_limit:
        fallback_transaction = db.begin_nested()
        try:
            db.execute(text("SET LOCAL enable_indexscan = off"))
            db.execute(text("SET LOCAL enable_indexonlyscan = off"))
            db.execute(text("SET LOCAL enable_bitmapscan = off"))
            rows = db.execute(statement).all()
        finally:
            fallback_transaction.rollback()
    return [
        SimilarQuestion(
            question_id=row.question_id,
            embedding_version=row.embedding_version,
            distance=float(row.distance),
        )
        for row in rows
    ]


def assert_embedding_namespace_readable(db: Session, embedding_version: str) -> None:
    """校验 embedding_version 对应命名空间可读（非隔离）。"""

    _assert_embedding_namespace_readable(db, embedding_version)


def _assert_embedding_namespace_readable(db: Session, embedding_version: str) -> None:
    binding = db.scalar(
        select(ModelBinding).where(ModelBinding.embedding_version == embedding_version)
    )
    if binding is None:
        raise EmbeddingRepositoryError(
            "embedding namespace owner is unavailable",
            code="EMBEDDING_NAMESPACE_UNAVAILABLE",
            retryable=False,
        )
    if binding.embedding_namespace_state != TRUSTED_EMBEDDING_NAMESPACE:
        raise EmbeddingRepositoryError(
            "embedding namespace is quarantined; reprocess after repair completes",
            code=EMBEDDING_NAMESPACE_QUARANTINED,
            retryable=False,
        )


def find_similar_questions_for_candidate(
    db: Session,
    candidate_id: uuid.UUID,
    candidate_embedding: list[float],
    *,
    limit: int = MAX_SIMILAR_QUESTIONS,
) -> list[SimilarQuestion]:
    """按候选题所属任务冻结的向量版本检索相似题目。"""
    row = db.execute(
        select(ImportJob.stage_inputs)
        .join(QuestionCandidate, QuestionCandidate.import_job_id == ImportJob.id)
        .where(QuestionCandidate.id == candidate_id)
    ).one_or_none()
    if row is None:
        raise EmbeddingRepositoryError("candidate import job is unavailable")
    snapshot = (row.stage_inputs or {}).get("embedding_binding_snapshot")
    if not isinstance(snapshot, Mapping):
        raise EmbeddingRepositoryError("candidate embedding snapshot is unavailable")
    version = snapshot.get("embedding_version")
    if not isinstance(version, str) or not version:
        raise EmbeddingRepositoryError("candidate embedding version is unavailable")
    return find_similar_questions(
        db,
        candidate_embedding,
        embedding_version=version,
        limit=limit,
    )


def _candidate_content(candidate: QuestionCandidate) -> dict[str, object]:
    return {
        "question_type": candidate.question_type.value,
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
        "formulas": candidate.formulas,
    }


def _question_content(question: Question) -> dict[str, object]:
    return {
        "question_type": question.question_type.value,
        "stem_text": question.stem_text,
        "options_json": question.options_json,
        "formulas": question.formulas,
    }


def _validate_vector(vector: list[float]) -> None:
    if len(vector) != EMBEDDING_DIMENSION:
        raise EmbeddingRepositoryError("embedding vector dimension is invalid")


def _snapshot_uuid(snapshot: Mapping[str, object], key: str) -> uuid.UUID:
    raw = snapshot.get(key)
    if not isinstance(raw, str):
        raise _snapshot_error()
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise _snapshot_error() from exc


def _snapshot_int(
    snapshot: Mapping[str, object],
    key: str,
    *,
    default: int | None = None,
) -> int:
    value = snapshot.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise _snapshot_error()
    return value


def _parameter_int(parameters: Mapping[str, object], key: str, *, default: int) -> int:
    value = parameters.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EmbeddingRepositoryError(
            "invalid active embedding binding",
            code="EMBEDDING_BINDING_INVALID",
            retryable=False,
        )
    return value


def _snapshot_string(snapshot: Mapping[str, object], key: str) -> str:
    value = snapshot.get(key)
    if not isinstance(value, str):
        raise _snapshot_error()
    return value


def _snapshot_error() -> EmbeddingRepositoryError:
    return EmbeddingRepositoryError(
        "embedding stage snapshot is invalid",
        code="EMBEDDING_SNAPSHOT_INVALID",
        retryable=False,
    )
