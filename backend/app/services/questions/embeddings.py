"""题目向量快照、存储与正式题相似检索。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Mapping, Sequence
import uuid

from sqlalchemy import String, cast, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.clients.embedding import (
    EMBEDDING_DIMENSION,
    EMBEDDING_ENCODING_FORMAT,
    EMBEDDING_MODEL,
    EmbeddingClientConfig,
    EmbeddingError,
)
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.provider_targets import validate_credential
from app.models import (
    EmbeddingRefreshFailure,
    ImportJob,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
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
from app.services.settings.binding_references import (
    VECTOR_AVAILABLE,
    acquire_reference,
    check_reference,
    release_reference,
)
from app.services.settings.purpose_controls import check_snapshot_admission, resolve_purpose
from app.utils.errors import BusinessError

MAX_SIMILAR_QUESTIONS = 20
TRUSTED_EMBEDDING_NAMESPACE = "trusted"
QUARANTINED_EMBEDDING_NAMESPACE = "quarantined"
EMBEDDING_NAMESPACE_QUARANTINED = "EMBEDDING_NAMESPACE_QUARANTINED"


class EmbeddingRepositoryError(RuntimeError):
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


@dataclass(frozen=True)
class EmbeddingRefreshScope:
    binding_id: uuid.UUID
    provider_revision_id: uuid.UUID
    embedding_version: str
    content_fingerprint: str
    question_id: uuid.UUID | None = None
    candidate_id: uuid.UUID | None = None

    def __post_init__(self) -> None:
        if (self.question_id is None) == (self.candidate_id is None):
            raise ValueError("embedding refresh scope must have exactly one owner")


@dataclass(frozen=True)
class EmbeddingBindingSnapshot:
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
            or binding.model_name != EMBEDDING_MODEL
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
            snapshot.model_name != EMBEDDING_MODEL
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
    snapshot: EmbeddingBindingSnapshot
    client_config: EmbeddingClientConfig


@dataclass(frozen=True)
class SimilarQuestion:
    question_id: uuid.UUID
    embedding_version: str
    distance: float


def active_embedding_snapshot(db: Session) -> EmbeddingBindingSnapshot:
    try:
        selection = resolve_purpose(db, QUESTION_EMBEDDING_PURPOSE)
    except BusinessError as exc:
        raise EmbeddingRepositoryError(
            "embedding purpose is unavailable", code=exc.code.value,
            retryable=exc.code.value == "CONFIG_UNAVAILABLE",
        ) from exc
    binding = db.get(ModelBinding, selection.binding_id) if selection.binding_id else None
    if binding is None:
        raise EmbeddingRepositoryError(
            "active embedding binding is unavailable",
            code="EMBEDDING_BINDING_UNAVAILABLE",
            retryable=True,
        )
    provider = db.get(ModelProvider, binding.provider_id)
    if provider is None:
        raise EmbeddingRepositoryError(
            "embedding provider is unavailable",
            code="EMBEDDING_PROVIDER_UNAVAILABLE",
            retryable=True,
        )
    revision = db.get(ModelProviderRevision, binding.provider_revision_id)
    if revision is None:
        raise EmbeddingRepositoryError(
            "embedding provider revision is unavailable",
            code="EMBEDDING_PROVIDER_REVISION_UNAVAILABLE",
            retryable=False,
        )
    return EmbeddingBindingSnapshot.from_models(binding, revision)


def refresh_question_embedding(
    db: Session,
    question_id: uuid.UUID,
    *,
    embed: Callable[[str, EmbeddingBindingSnapshot], list[float]],
) -> bool:
    return _refresh_embedding(db, question_id, owner_model=Question, embed=embed)


def refresh_candidate_embedding(
    db: Session,
    candidate_id: uuid.UUID,
    *,
    embed: Callable[[str, EmbeddingBindingSnapshot], list[float]],
) -> bool:
    return _refresh_embedding(db, candidate_id, owner_model=QuestionCandidate, embed=embed)


def _refresh_embedding(db: Session, owner_id: uuid.UUID, *, owner_model, embed) -> bool:
    """P0/P2 own short sessions; P1 never retains an owner or configuration lock."""
    from app.services.questions.publication import lock_question_embedding_purpose

    if db.new or db.dirty or db.deleted:
        raise ValueError("Embedding refresh requires a clean orchestration session")
    db.rollback()
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    reference = None
    scope = None
    owner_column = (
        QuestionEmbedding.question_id if owner_model is Question
        else QuestionEmbedding.candidate_id
    )
    try:
        with factory() as reader:
            control = lock_question_embedding_purpose(reader)
            generation = control.generation
            owner = reader.get(owner_model, owner_id)
            if owner is None:
                return False
            job_id = None
            if owner_model is Question:
                snapshot = active_embedding_snapshot(reader)
            else:
                job_id = owner.import_job_id
                job = reader.get(ImportJob, job_id)
                raw = (job.stage_inputs or {}).get("embedding_binding_snapshot") if job else None
                if not isinstance(raw, Mapping):
                    raise EmbeddingRepositoryError("candidate embedding snapshot is unavailable")
                snapshot = EmbeddingBindingSnapshot.from_stage_state(raw)
            _assert_embedding_snapshot_binding(reader, snapshot, for_update=True)
            check_snapshot_admission(
                reader, purpose=QUESTION_EMBEDDING_PURPOSE,
                binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id,
            )
            if job_id is not None:
                job = reader.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
                if job.cancel_requested:
                    raise _refresh_stale()
            owner = reader.get(owner_model, owner_id, with_for_update=True, populate_existing=True)
            if owner is None:
                return False
            version = owner.version
            content = _question_content(owner) if owner_model is Question else _candidate_content(owner)
            content_hash = embedding_content_hash(content)
            input_text = build_embedding_text(content)
            scope = EmbeddingRefreshScope(
                **({"question_id": owner_id} if owner_model is Question else {"candidate_id": owner_id}),
                binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id,
                embedding_version=snapshot.embedding_version,
                content_fingerprint=owner.content_fingerprint,
            )
            existing = reader.scalar(select(QuestionEmbedding).where(
                owner_column == owner_id,
                QuestionEmbedding.embedding_version == snapshot.embedding_version,
                QuestionEmbedding.content_hash == content_hash,
            ))
            if existing is not None:
                if owner_model is QuestionCandidate:
                    owner.embedding_status = "succeeded"
                _resolve_embedding_failure(reader, scope)
                reader.commit()
                db.expire_all()
                return False
            reference = acquire_reference(
                reader, binding_id=snapshot.binding_id,
                provider_revision_id=snapshot.provider_revision_id,
                owner_type="search", owner_id=uuid.uuid4(), execution_token=uuid.uuid4(),
                expires_at=datetime.now(timezone.utc) + timedelta(seconds=60),
            )
            reader.commit()

        vector = embed(input_text, snapshot)
        _validate_vector(vector)
        with factory() as writer:
            control = lock_question_embedding_purpose(writer)
            _assert_embedding_snapshot_binding(writer, snapshot, for_update=True)
            check_snapshot_admission(
                writer, purpose=QUESTION_EMBEDDING_PURPOSE,
                binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id,
            )
            check_reference(writer, reference.id, reference.execution_token)
            if owner_model is Question and (
                control.generation != generation or control.active_binding_id != snapshot.binding_id
            ):
                raise _refresh_stale()
            if job_id is not None:
                job = writer.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
                if job is None or job.cancel_requested:
                    raise _refresh_stale()
                current = (job.stage_inputs or {}).get("embedding_binding_snapshot")
                if not isinstance(current, Mapping) or EmbeddingBindingSnapshot.from_stage_state(current) != snapshot:
                    raise _refresh_stale()
            owner = writer.get(owner_model, owner_id, with_for_update=True, populate_existing=True)
            if owner is None:
                return False
            current_content = _question_content(owner) if owner_model is Question else _candidate_content(owner)
            if owner.version != version or embedding_content_hash(current_content) != content_hash:
                raise _refresh_stale()
            if owner_model is QuestionCandidate:
                upsert_candidate_embeddings(writer, [owner], [vector], snapshot)
                owner.embedding_status = "succeeded"
            else:
                statement = insert(QuestionEmbedding).values(
                    question_id=owner_id, embedding_model=snapshot.model_name,
                    embedding_dimension=EMBEDDING_DIMENSION, output_dtype=EMBEDDING_ENCODING_FORMAT,
                    embedding_version=snapshot.embedding_version, content_hash=content_hash,
                    embedding=vector,
                )
                writer.execute(statement.on_conflict_do_update(
                    index_elements=["question_id", "embedding_version"],
                    index_where=QuestionEmbedding.question_id.is_not(None),
                    set_={name: getattr(statement.excluded, name) for name in (
                        "embedding_model", "embedding_dimension", "output_dtype", "content_hash", "embedding",
                    )},
                ))
            _resolve_embedding_failure(writer, scope)
            writer.commit()
        db.expire_all()
        return True
    except (EmbeddingError, EmbeddingRepositoryError) as exc:
        raise EmbeddingRepositoryError(
            str(exc), code=exc.code, retryable=exc.retryable,
            scope=getattr(exc, "scope", None) or scope,
        ) from exc
    except BusinessError as exc:
        raise EmbeddingRepositoryError(
            "embedding refresh admission denied", code=exc.code.value,
            retryable=exc.code.value in {"CONFIG_UNAVAILABLE", "VERSION_CONFLICT"}, scope=scope,
        ) from exc
    finally:
        if reference is not None:
            with factory() as cleanup:
                release_reference(cleanup, reference.id, reference.execution_token, "refresh_finished")
                cleanup.commit()


def _refresh_stale() -> EmbeddingRepositoryError:
    return EmbeddingRepositoryError(
        "embedding refresh inputs changed", code="EMBEDDING_REFRESH_STALE", retryable=True,
    )


def question_embedding_refresh_scope(
    db: Session,
    question_id: uuid.UUID,
) -> EmbeddingRefreshScope | None:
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
        revision = (
            db.get(ModelProviderRevision, binding.provider_revision_id)
            if binding is not None
            else None
        )
        scope = (
            EmbeddingRefreshScope(
                question_id=question.id,
                binding_id=binding.id,
                provider_revision_id=revision.id,
                embedding_version=binding.embedding_version,
                content_fingerprint=question.content_fingerprint,
            )
            if binding is not None
            and revision is not None
            and revision.provider_id == binding.provider_id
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
    )


def candidate_embedding_refresh_scope(
    db: Session,
    candidate_id: uuid.UUID,
) -> EmbeddingRefreshScope | None:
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
    )


def record_embedding_refresh_failure(
    db: Session,
    scope: EmbeddingRefreshScope,
    *,
    error_code: str,
    error_detail: str,
) -> EmbeddingRefreshFailure | None:
    owner = _lock_refresh_owner(db, scope)
    if owner is None or owner.content_fingerprint != scope.content_fingerprint:
        db.rollback()
        return None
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
        provider_revision = db.get(ModelProviderRevision, binding.provider_revision_id)
        if (
            provider_revision is not None
            and provider_revision.provider_id == binding.provider_id
        ):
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
    candidate_ids = list(
        db.scalars(
            select(QuestionCandidate.id)
            .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
            .where(
                QuestionCandidate.embedding_status == "stale",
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
    if getattr(binding, "vector_storage_state", VECTOR_AVAILABLE) != VECTOR_AVAILABLE:
        raise EmbeddingRepositoryError(
            "Original embedding namespace has been cleaned",
            code="SNAPSHOT_EXPIRED",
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
        or provider_revision.revoked_at is not None
        or not provider_revision.api_key_ciphertext
    ):
        raise EmbeddingRepositoryError(
            "embedding provider revision is unavailable",
            code="EMBEDDING_PROVIDER_REVISION_UNAVAILABLE",
            retryable=False,
        )
    try:
        check_snapshot_admission(
            db, purpose=binding.purpose, binding_id=binding.id,
            provider_revision_id=snapshot.provider_revision_id,
        )
    except BusinessError as exc:
        raise EmbeddingRepositoryError(
            "embedding configuration admission denied", code=exc.code.value,
            retryable=exc.code.value == "CONFIG_UNAVAILABLE",
        ) from None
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
    try:
        validate_credential(provider_revision.api_base_url, secret.plaintext)
    except BusinessError:
        raise EmbeddingRepositoryError(
            "embedding provider credential or deployment target is unavailable",
            code="EMBEDDING_CREDENTIAL_UNAVAILABLE",
            retryable=False,
        ) from None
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
            admission_check=_snapshot_admission_callback(db, binding.purpose, snapshot),
        ),
    )


def _snapshot_admission_callback(db: Session, purpose: str, snapshot: EmbeddingBindingSnapshot):
    from sqlalchemy.orm import sessionmaker

    bind = db.get_bind()
    factory = sessionmaker(bind=getattr(bind, "engine", bind), expire_on_commit=False)

    def check() -> None:
        with factory() as session:
            try:
                check_snapshot_admission(
                    session, purpose=purpose, binding_id=snapshot.binding_id,
                    provider_revision_id=snapshot.provider_revision_id,
                )
            except BusinessError as exc:
                raise EmbeddingError("embedding configuration admission denied", retryable=False, code=exc.code.value) from None

    return check


def upsert_candidate_embeddings(
    db: Session,
    candidates: Sequence[QuestionCandidate],
    vectors: Sequence[list[float]],
    snapshot: EmbeddingBindingSnapshot,
) -> None:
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
    if getattr(binding, "vector_storage_state", VECTOR_AVAILABLE) != VECTOR_AVAILABLE:
        raise EmbeddingRepositoryError(
            "Original embedding namespace has been cleaned",
            code="SNAPSHOT_EXPIRED",
            retryable=False,
        )


def find_similar_questions_for_candidate(
    db: Session,
    candidate_id: uuid.UUID,
    candidate_embedding: list[float],
    *,
    limit: int = MAX_SIMILAR_QUESTIONS,
) -> list[SimilarQuestion]:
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
