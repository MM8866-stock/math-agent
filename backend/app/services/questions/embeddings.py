"""题目向量快照、存储与正式题相似检索。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence
import uuid

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.clients.embedding import (
    EMBEDDING_DIMENSION,
    EMBEDDING_ENCODING_FORMAT,
    EMBEDDING_MODEL,
    EmbeddingClientConfig,
)
from app.models import (
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.questions.embedding_text import embedding_content_hash
from app.services.secrets import decrypt_secret_with_rotation

QUESTION_EMBEDDING_PURPOSE = "question_embedding"
MAX_SIMILAR_QUESTIONS = 20


class EmbeddingRepositoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class EmbeddingBindingSnapshot:
    binding_id: uuid.UUID
    binding_config_version: int
    provider_id: uuid.UUID
    provider_version: int
    api_url: str
    model_name: str
    embedding_version: str
    api_path: str
    max_input_tokens: int
    batch_token_budget: int

    @classmethod
    def from_models(
        cls,
        binding: ModelBinding,
        provider: ModelProvider,
    ) -> "EmbeddingBindingSnapshot":
        parameters = dict(binding.parameters or {})
        if (
            binding.purpose != QUESTION_EMBEDDING_PURPOSE
            or binding.model_name != EMBEDDING_MODEL
            or parameters.get("dimension") != EMBEDDING_DIMENSION
            or parameters.get("encoding_format") != EMBEDDING_ENCODING_FORMAT
            or not isinstance(parameters.get("vector_text_version"), str)
        ):
            raise EmbeddingRepositoryError("invalid active embedding binding")
        return cls(
            binding_id=binding.id,
            binding_config_version=binding.config_version,
            provider_id=provider.id,
            provider_version=provider.version,
            api_url=provider.api_base_url,
            model_name=binding.model_name,
            embedding_version=parameters["vector_text_version"],
            api_path=str(parameters.get("api_path", "/embeddings")),
            max_input_tokens=int(parameters.get("max_input_tokens", 8192)),
            batch_token_budget=int(parameters.get("batch_token_budget", 16384)),
        )

    def to_stage_state(self) -> dict[str, object]:
        return {
            "binding_id": str(self.binding_id),
            "binding_config_version": self.binding_config_version,
            "provider_id": str(self.provider_id),
            "provider_version": self.provider_version,
            "api_url": self.api_url,
            "model_name": self.model_name,
            "embedding_version": self.embedding_version,
            "api_path": self.api_path,
            "max_input_tokens": self.max_input_tokens,
            "batch_token_budget": self.batch_token_budget,
        }


@dataclass(frozen=True)
class ResolvedEmbeddingBinding:
    snapshot: EmbeddingBindingSnapshot
    client_config: EmbeddingClientConfig


@dataclass(frozen=True)
class SimilarQuestion:
    question_id: uuid.UUID
    embedding_version: str
    distance: float


def resolve_embedding_binding(
    db: Session,
    *,
    saved_snapshot: Mapping[str, object] | None = None,
) -> ResolvedEmbeddingBinding:
    if saved_snapshot is None:
        binding = db.scalar(
            select(ModelBinding)
            .where(
                ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
                ModelBinding.status == ModelBindingStatus.active,
                ModelBinding.is_enabled.is_(True),
            )
            .with_for_update()
        )
    else:
        binding_id = _snapshot_uuid(saved_snapshot, "binding_id")
        binding = db.scalar(
            select(ModelBinding)
            .where(ModelBinding.id == binding_id)
            .with_for_update()
        )
    if binding is None:
        raise EmbeddingRepositoryError("active embedding binding is unavailable")
    provider = db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
    )
    if (
        provider is None
        or not provider.is_enabled
        or binding.status != ModelBindingStatus.active
        or not binding.is_enabled
    ):
        raise EmbeddingRepositoryError("active embedding provider is unavailable")
    snapshot = EmbeddingBindingSnapshot.from_models(binding, provider)
    if saved_snapshot is not None and snapshot.to_stage_state() != dict(saved_snapshot):
        raise EmbeddingRepositoryError("embedding binding changed after stage claim")
    secret = decrypt_secret_with_rotation(provider.api_key_ciphertext)
    return ResolvedEmbeddingBinding(
        snapshot=snapshot,
        client_config=EmbeddingClientConfig(
            api_url=snapshot.api_url,
            api_key=secret.plaintext,
            model_name=snapshot.model_name,
            api_path=snapshot.api_path,
            max_input_tokens=snapshot.max_input_tokens,
            batch_token_budget=snapshot.batch_token_budget,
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
    limit: int = MAX_SIMILAR_QUESTIONS,
) -> list[SimilarQuestion]:
    if len(candidate_embedding) != EMBEDDING_DIMENSION:
        raise EmbeddingRepositoryError("candidate embedding dimension is invalid")
    active_version = _active_embedding_version(db)
    effective_limit = min(max(limit, 0), MAX_SIMILAR_QUESTIONS)
    if effective_limit == 0:
        return []
    distance = QuestionEmbedding.embedding.cosine_distance(candidate_embedding)
    rows = db.execute(
        select(
            QuestionEmbedding.question_id,
            QuestionEmbedding.embedding_version,
            distance.label("distance"),
        )
        .where(
            QuestionEmbedding.question_id.is_not(None),
            QuestionEmbedding.embedding_version == active_version,
        )
        .order_by(distance, QuestionEmbedding.question_id)
        .limit(effective_limit)
    ).all()
    return [
        SimilarQuestion(
            question_id=row.question_id,
            embedding_version=row.embedding_version,
            distance=float(row.distance),
        )
        for row in rows
    ]


def _active_embedding_version(db: Session) -> str:
    binding = db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.is_enabled.is_(True),
        )
    )
    if binding is None:
        raise EmbeddingRepositoryError("active embedding binding is unavailable")
    version = (binding.parameters or {}).get("vector_text_version")
    if not isinstance(version, str) or not version:
        raise EmbeddingRepositoryError("active embedding version is unavailable")
    return version


def _candidate_content(candidate: QuestionCandidate) -> dict[str, object]:
    return {
        "question_type": candidate.question_type.value,
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
        "formulas": candidate.formulas,
    }


def _snapshot_uuid(snapshot: Mapping[str, object], key: str) -> uuid.UUID:
    raw = snapshot.get(key)
    if not isinstance(raw, str):
        raise EmbeddingRepositoryError("embedding stage snapshot is invalid")
    try:
        return uuid.UUID(raw)
    except ValueError as exc:
        raise EmbeddingRepositoryError("embedding stage snapshot is invalid") from exc
