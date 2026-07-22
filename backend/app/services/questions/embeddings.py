"""题目向量快照、存储与正式题相似检索。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping, Sequence
import uuid

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.clients.embedding import (
    EMBEDDING_DIMENSION,
    EMBEDDING_ENCODING_FORMAT,
    EMBEDDING_MODEL,
    EmbeddingClientConfig,
)
from app.models import (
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

QUESTION_EMBEDDING_PURPOSE = "question_embedding"
MAX_SIMILAR_QUESTIONS = 20


class EmbeddingRepositoryError(RuntimeError):
    pass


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
        parameters = dict(binding.parameters or {})
        batch_size = _parameter_int(parameters, "batch_size", default=64)
        max_concurrency = _parameter_int(parameters, "max_concurrency", default=1)
        timeout_seconds = _parameter_int(parameters, "timeout_seconds", default=60)
        max_attempts = _parameter_int(parameters, "max_attempts", default=3)
        if (
            binding.purpose != QUESTION_EMBEDDING_PURPOSE
            or binding.model_name != EMBEDDING_MODEL
            or parameters.get("dimension") != EMBEDDING_DIMENSION
            or parameters.get("encoding_format") != EMBEDDING_ENCODING_FORMAT
            or not isinstance(parameters.get("vector_text_version"), str)
            or not isinstance(parameters.get("api_path"), str)
            or not isinstance(parameters.get("max_input_tokens"), int)
            or not isinstance(parameters.get("batch_token_budget"), int)
            or not isinstance(binding.embedding_version, str)
            or not binding.embedding_version
            or not 1 <= batch_size <= 64
            or not 1 <= max_concurrency <= 8
            or not 1 <= timeout_seconds <= 300
            or not 1 <= max_attempts <= 5
        ):
            raise EmbeddingRepositoryError("invalid active embedding binding")
        return cls(
            binding_id=binding.id,
            binding_config_version=binding.config_version,
            provider_revision_id=provider_revision.id,
            provider_revision_version=provider_revision.provider_version,
            model_name=binding.model_name,
            embedding_version=binding.embedding_version,
            api_path=parameters["api_path"],
            max_input_tokens=parameters["max_input_tokens"],
            batch_token_budget=parameters["batch_token_budget"],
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
            raise EmbeddingRepositoryError("embedding stage snapshot is invalid")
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
    binding = db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    if binding is None:
        raise EmbeddingRepositoryError("active embedding binding is unavailable")
    provider = db.get(ModelProvider, binding.provider_id)
    if provider is None:
        raise EmbeddingRepositoryError("embedding provider is unavailable")
    revision = db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None:
        raise EmbeddingRepositoryError("embedding provider revision is unavailable")
    return EmbeddingBindingSnapshot.from_models(binding, revision)


def refresh_question_embedding(
    db: Session,
    question_id: uuid.UUID,
    *,
    embed: Callable[[str, EmbeddingBindingSnapshot], list[float]],
) -> bool:
    question = db.scalar(
        select(Question).where(Question.id == question_id).with_for_update()
    )
    if question is None:
        return False
    snapshot = active_embedding_snapshot(db)
    content = _question_content(question)
    content_hash = embedding_content_hash(content)
    existing = db.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == question.id,
            QuestionEmbedding.embedding_version == snapshot.embedding_version,
            QuestionEmbedding.content_hash == content_hash,
        )
    )
    if existing is not None:
        db.rollback()
        return False
    vector = embed(build_embedding_text(content), snapshot)
    _validate_vector(vector)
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
    db.commit()
    return True


def refresh_candidate_embedding(
    db: Session,
    candidate_id: uuid.UUID,
    *,
    embed: Callable[[str, EmbeddingBindingSnapshot], list[float]],
) -> bool:
    candidate = db.scalar(
        select(QuestionCandidate)
        .where(QuestionCandidate.id == candidate_id)
        .with_for_update()
    )
    if candidate is None:
        return False
    job = db.get(ImportJob, candidate.import_job_id)
    raw_snapshot = (
        (job.stage_inputs or {}).get("embedding_binding_snapshot") if job else None
    )
    if not isinstance(raw_snapshot, Mapping):
        raise EmbeddingRepositoryError("candidate embedding snapshot is unavailable")
    snapshot = EmbeddingBindingSnapshot.from_stage_state(raw_snapshot)
    content = _candidate_content(candidate)
    content_hash = embedding_content_hash(content)
    existing = db.scalar(
        select(QuestionEmbedding).where(
            QuestionEmbedding.candidate_id == candidate.id,
            QuestionEmbedding.embedding_version == snapshot.embedding_version,
            QuestionEmbedding.content_hash == content_hash,
        )
    )
    if existing is not None:
        candidate.embedding_status = "succeeded"
        db.commit()
        return False
    vector = embed(build_embedding_text(content), snapshot)
    _validate_vector(vector)
    upsert_candidate_embeddings(db, [candidate], [vector], snapshot)
    candidate.embedding_status = "succeeded"
    db.commit()
    return True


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
    if binding is None:
        return [], []
    has_current_embedding = (
        select(QuestionEmbedding.id)
        .where(
            QuestionEmbedding.question_id == Question.id,
            QuestionEmbedding.embedding_version == binding.embedding_version,
        )
        .exists()
    )
    question_ids = list(
        db.scalars(
            select(Question.id)
            .where(~has_current_embedding)
            .order_by(Question.id)
            .limit(limit)
        ).all()
    )
    candidate_ids = list(
        db.scalars(
            select(QuestionCandidate.id)
            .where(QuestionCandidate.embedding_status == "stale")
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
        raise EmbeddingRepositoryError("embedding stage snapshot is required")
    snapshot = EmbeddingBindingSnapshot.from_stage_state(saved_snapshot)
    provider_revision = db.scalar(
        select(ModelProviderRevision)
        .where(ModelProviderRevision.id == snapshot.provider_revision_id)
        .with_for_update()
    )
    if (
        provider_revision is None
        or provider_revision.provider_version != snapshot.provider_revision_version
        or not provider_revision.api_key_ciphertext
    ):
        raise EmbeddingRepositoryError("embedding provider revision is unavailable")
    provider = db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == provider_revision.provider_id)
        .with_for_update()
    )
    if provider is None or not provider.is_enabled:
        raise EmbeddingRepositoryError("embedding provider is unavailable")
    try:
        secret = decrypt_secret_with_rotation(provider_revision.api_key_ciphertext)
    except (
        ModelSecretConfigurationError,
        ModelSecretDecryptionError,
        UnicodeDecodeError,
    ) as exc:
        raise EmbeddingRepositoryError(
            "embedding provider credential is unavailable"
        ) from exc
    if not secret.plaintext.strip():
        raise EmbeddingRepositoryError("embedding provider credential is unavailable")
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
    if len(candidates) != len(vectors):
        raise EmbeddingRepositoryError("candidate and vector counts do not match")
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
) -> list[SimilarQuestion]:
    if len(candidate_embedding) != EMBEDDING_DIMENSION:
        raise EmbeddingRepositoryError("candidate embedding dimension is invalid")
    if not embedding_version:
        raise EmbeddingRepositoryError("embedding version is required")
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
        raise EmbeddingRepositoryError("embedding stage snapshot is invalid")
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise EmbeddingRepositoryError("embedding stage snapshot is invalid") from exc


def _snapshot_int(
    snapshot: Mapping[str, object],
    key: str,
    *,
    default: int | None = None,
) -> int:
    value = snapshot.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EmbeddingRepositoryError("embedding stage snapshot is invalid")
    return value


def _parameter_int(parameters: Mapping[str, object], key: str, *, default: int) -> int:
    value = parameters.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise EmbeddingRepositoryError("invalid active embedding binding")
    return value


def _snapshot_string(snapshot: Mapping[str, object], key: str) -> str:
    value = snapshot.get(key)
    if not isinstance(value, str):
        raise EmbeddingRepositoryError("embedding stage snapshot is invalid")
    return value
