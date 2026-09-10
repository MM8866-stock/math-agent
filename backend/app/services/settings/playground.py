"""管理员向量试算：固定配置快照、限额出站且绝不写入业务题库。"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

import httpx
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import EMBEDDING_DIMENSION, QUESTION_EMBEDDING_PURPOSE
from app.clients.embedding_validation import is_valid_embedding_vector
from app.clients.provider_gateway import BoundedResponse, ModelProviderHttpGateway
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.review_policy import ReviewPolicy
from app.schemas.model_hub import (
    EmbeddingSimilarityDto,
    EmbeddingSimilarityRequest,
    EmbeddingSimilarityThresholdsDto,
)
from app.services.questions.embedding_text import build_embedding_text
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    EmbeddingRepositoryError,
)
from app.services.questions.normalization import normalize_question
from app.services.secrets import decrypt_secret_with_rotation
from app.services.settings.call_telemetry import (
    CallTelemetryContext,
    persist_attempt_records,
)
from app.services.settings.diagnostic_limits import (
    DiagnosticLimiter,
    diagnostic_request_hash,
    execute_diagnostic_attempt,
)
from app.services.settings.purpose_controls import check_snapshot_admission
from app.utils.errors import BusinessError, ErrorCode


_ALLOWED_BINDING_STATUSES = {
    ModelBindingStatus.draft,
    ModelBindingStatus.ready,
    ModelBindingStatus.active,
}
_PLAYGROUND_OPERATION = "embedding_similarity"
_PLAYGROUND_TOTAL_TIMEOUT_SECONDS = 15
_MAX_PLAYGROUND_INPUT_UNITS = 8_192


@dataclass(frozen=True)
class _PlaygroundSnapshot:
    binding_id: uuid.UUID
    provider_revision_id: uuid.UUID
    model_name: str
    config_version: int
    api_base_url: str
    api_path: str
    api_key: str = field(repr=False)
    max_input_tokens: int = _MAX_PLAYGROUND_INPUT_UNITS
    batch_token_budget: int = _MAX_PLAYGROUND_INPUT_UNITS
    policy_version: int = 0
    similar_candidate_threshold: Decimal = Decimal(0)
    auto_duplicate_threshold: Decimal = Decimal(0)


class EmbeddingPlaygroundService:
    """每次请求使用固定 binding/policy 快照，正文不进入缓存、审计或业务表。"""

    async def evaluate_similarity(
        self,
        db: AsyncSession,
        *,
        body: EmbeddingSimilarityRequest,
        actor: Identity,
        gateway: ModelProviderHttpGateway,
        diagnostic_limiter: DiagnosticLimiter | None,
        client_ip: str | None,
    ) -> EmbeddingSimilarityDto:
        started_at = time.monotonic()
        deadline = _playground_deadline()
        try:
            # 这层同时覆盖预处理、绑定/策略锁、诊断预算和 HTTP；不能只把
            # timeout 放在 gateway 周围而让数据库锁等待越过 15 秒边界。
            async with asyncio.timeout(_PLAYGROUND_TOTAL_TIMEOUT_SECONDS):
                return await self._evaluate_with_deadline(
                    db,
                    body=body,
                    actor=actor,
                    gateway=gateway,
                    diagnostic_limiter=diagnostic_limiter,
                    client_ip=client_ip,
                    started_at=started_at,
                    deadline=deadline,
                )
        except TimeoutError:
            await _rollback_safely(db)
            raise BusinessError(
                ErrorCode.UPSTREAM_TIMEOUT,
                "Embedding playground request timed out",
            ) from None
        except SQLAlchemyError as exc:
            await _rollback_safely(db)
            if _is_database_timeout(exc):
                raise BusinessError(
                    ErrorCode.UPSTREAM_TIMEOUT,
                    "Embedding playground request timed out",
                ) from None
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Embedding playground configuration is unavailable",
            ) from None

    async def _evaluate_with_deadline(
        self,
        db: AsyncSession,
        *,
        body: EmbeddingSimilarityRequest,
        actor: Identity,
        gateway: ModelProviderHttpGateway,
        diagnostic_limiter: DiagnosticLimiter | None,
        client_ip: str | None,
        started_at: float,
        deadline: datetime,
    ) -> EmbeddingSimilarityDto:
        input_a = _preprocess_text(body.text_a)
        input_b = _preprocess_text(body.text_b)
        units = _diagnostic_units(input_a, input_b)
        _validate_total_input_units(units)
        snapshot = await _load_snapshot(
            db,
            binding_id=body.binding_id,
            deadline=deadline,
        )
        _validate_binding_input_limits(snapshot, input_a, input_b, units)
        logical_call_id = uuid.uuid4()
        attempt_id = uuid.uuid4()
        telemetry = CallTelemetryContext(
            logical_call_id=logical_call_id,
            purpose=QUESTION_EMBEDDING_PURPOSE,
            binding_id=snapshot.binding_id,
            revision_id=snapshot.provider_revision_id,
            model=snapshot.model_name,
            operation="embedding",
        )

        async def invoke() -> tuple[list[float], list[float]]:
            try:
                # 锁定快照后仍在发送前重新准入；该检查提交后才进入 HTTP。
                await _check_snapshot_admission(db, snapshot, deadline=deadline)
                remaining = _remaining_seconds(deadline)
                response = await gateway.request(
                    snapshot.api_base_url,
                    "embedding",
                    {
                        "model": snapshot.model_name,
                        "input": [input_a, input_b],
                        "dimensions": EMBEDDING_DIMENSION,
                        "encoding_format": "float",
                    },
                    snapshot.api_key,
                    time.monotonic() + remaining,
                    api_path=snapshot.api_path,
                    telemetry=telemetry,
                    telemetry_attempt_id=attempt_id,
                )
                return _extract_vectors(response)
            except BusinessError:
                raise
            except (TimeoutError, httpx.TimeoutException):
                raise BusinessError(
                    ErrorCode.UPSTREAM_TIMEOUT,
                    "Embedding playground request timed out",
                ) from None
            except (
                httpx.HTTPStatusError,
                httpx.NetworkError,
                httpx.TransportError,
                OSError,
            ):
                raise BusinessError(
                    ErrorCode.UPSTREAM_ERROR,
                    "Embedding playground provider is unavailable",
                ) from None
            except ValueError:
                raise BusinessError(
                    ErrorCode.BINDING_FAILED,
                    "Embedding playground response was rejected",
                ) from None
            finally:
                await persist_attempt_records(db, telemetry)

        if diagnostic_limiter is None:
            vector_a, vector_b = await invoke()
        else:
            vector_a, vector_b = await execute_diagnostic_attempt(
                db,
                limiter=diagnostic_limiter,
                actor_id=actor.user_id,
                client_ip=client_ip,
                logical_call_id=logical_call_id,
                request_hash=diagnostic_request_hash(
                    operation=_PLAYGROUND_OPERATION,
                    subject_id=snapshot.binding_id,
                    config_version=snapshot.config_version,
                    units=units,
                ),
                units=units,
                deadline=deadline,
                invoke=invoke,
                receipt_outcome=lambda _vectors: "similarity_computed",
                usage_units=lambda _vectors: units,
                attempt_id=attempt_id,
            )

        similarity = _cosine_similarity(vector_a, vector_b)
        decision = _decision_for(snapshot, similarity)
        thresholds = EmbeddingSimilarityThresholdsDto(
            similar_candidate=float(snapshot.similar_candidate_threshold),
            auto_duplicate=float(snapshot.auto_duplicate_threshold),
        )
        return EmbeddingSimilarityDto(
            binding_id=snapshot.binding_id,
            model_name=snapshot.model_name,
            config_version=snapshot.config_version,
            policy_version=snapshot.policy_version,
            similarity=similarity,
            decision=decision,
            thresholds=thresholds,
            dimensions=EMBEDDING_DIMENSION,
            duration_ms=max(0, round((time.monotonic() - started_at) * 1000)),
            notice=_notice_for(decision, similarity, thresholds),
        )


async def _load_snapshot(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    deadline: datetime,
) -> _PlaygroundSnapshot:
    await _set_snapshot_transaction_deadline(db, deadline=deadline)
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.purpose != QUESTION_EMBEDDING_PURPOSE:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Embedding playground requires a question embedding binding",
        )
    if binding.status not in _ALLOWED_BINDING_STATUSES:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding is not available for the embedding playground",
        )
    try:
        checked_binding, revision = await db.run_sync(
            lambda session: check_snapshot_admission(
                session,
                purpose=QUESTION_EMBEDDING_PURPOSE,
                binding_id=binding.id,
                provider_revision_id=binding.provider_revision_id,
            )
        )
        embedding_snapshot = EmbeddingBindingSnapshot.from_models(checked_binding, revision)
    except EmbeddingRepositoryError as exc:
        code = (
            ErrorCode.EMBEDDING_NAMESPACE_QUARANTINED
            if exc.code == "EMBEDDING_NAMESPACE_QUARANTINED"
            else ErrorCode.MODEL_NOT_CONFIGURED
        )
        raise BusinessError(code, "Embedding playground binding is unavailable") from None
    try:
        api_key = decrypt_secret_with_rotation(revision.api_key_ciphertext).plaintext
    except Exception:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Embedding playground credential is unavailable",
        ) from None
    policy = await db.scalar(
        select(ReviewPolicy)
        .where(ReviewPolicy.is_current.is_(True))
        .with_for_update()
    )
    if policy is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Review policy is unavailable for the embedding playground",
        )
    snapshot = _PlaygroundSnapshot(
        binding_id=embedding_snapshot.binding_id,
        provider_revision_id=embedding_snapshot.provider_revision_id,
        model_name=embedding_snapshot.model_name,
        config_version=embedding_snapshot.binding_config_version,
        api_base_url=revision.api_base_url,
        api_path=embedding_snapshot.api_path,
        api_key=api_key,
        max_input_tokens=embedding_snapshot.max_input_tokens,
        batch_token_budget=embedding_snapshot.batch_token_budget,
        policy_version=policy.version,
        similar_candidate_threshold=Decimal(str(policy.similar_candidate_threshold)),
        auto_duplicate_threshold=Decimal(str(policy.auto_duplicate_threshold)),
    )
    await db.commit()
    return snapshot


async def _check_snapshot_admission(
    db: AsyncSession,
    snapshot: _PlaygroundSnapshot,
    *,
    deadline: datetime,
) -> None:
    try:
        await _set_snapshot_transaction_deadline(db, deadline=deadline)
        await db.run_sync(
            lambda session: check_snapshot_admission(
                session,
                purpose=QUESTION_EMBEDDING_PURPOSE,
                binding_id=snapshot.binding_id,
                provider_revision_id=snapshot.provider_revision_id,
            )
        )
        await db.commit()
    except BusinessError:
        await db.rollback()
        raise


def _preprocess_text(value: str) -> str:
    normalized = normalize_question({"stem": value})
    if not normalized.stem:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Embedding playground text has no embeddable question content",
        )
    return build_embedding_text({"stem": value})


def _diagnostic_units(*inputs: str) -> int:
    # 与生产 EmbeddingClient 相同，UTF-8 字节数是 tokenizer 的保守上界。
    return sum(len(item.encode("utf-8")) for item in inputs)


def _validate_total_input_units(units: int) -> None:
    if units > _MAX_PLAYGROUND_INPUT_UNITS:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Embedding playground input exceeds the total token limit",
        )


def _validate_binding_input_limits(
    snapshot: _PlaygroundSnapshot,
    input_a: str,
    input_b: str,
    total_units: int,
) -> None:
    input_units = (_diagnostic_units(input_a), _diagnostic_units(input_b))
    if (
        any(units > snapshot.max_input_tokens for units in input_units)
        or total_units > snapshot.batch_token_budget
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Embedding playground input exceeds the fixed binding limit",
        )


def _playground_deadline() -> datetime:
    return datetime.now(timezone.utc) + timedelta(
        seconds=_PLAYGROUND_TOTAL_TIMEOUT_SECONDS
    )


def _remaining_seconds(deadline: datetime) -> float:
    remaining = (deadline - datetime.now(timezone.utc)).total_seconds()
    if remaining <= 0:
        raise TimeoutError("Embedding playground deadline elapsed")
    return remaining


async def _set_snapshot_transaction_deadline(
    db: AsyncSession,
    *,
    deadline: datetime,
) -> None:
    remaining_ms = math.floor(_remaining_seconds(deadline) * 1000)
    if remaining_ms <= 0:
        raise TimeoutError("Embedding playground database deadline elapsed")
    timeout_value = f"{remaining_ms}ms"
    await db.execute(
        text(
            "SELECT set_config('lock_timeout', :timeout_value, true), "
            "set_config('statement_timeout', :timeout_value, true)"
        ),
        {"timeout_value": timeout_value},
    )


async def _rollback_safely(db: AsyncSession) -> None:
    if db.in_transaction():
        await db.rollback()


def _is_database_timeout(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if getattr(current, "pgcode", None) in {"55P03", "57014"}:
            return True
        message = str(current).lower()
        if any(
            marker in message
            for marker in (
                "lock timeout",
                "lock_not_available",
                "statement timeout",
                "querycanceled",
            )
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


def _extract_vectors(response: BoundedResponse) -> tuple[list[float], list[float]]:
    payload = response.payload
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) != 2:
        raise ValueError("invalid_embedding_response")
    vectors: list[list[float]] = []
    for index, item in enumerate(data):
        raw_vector = item.get("embedding") if isinstance(item, dict) else None
        if not isinstance(item, dict) or item.get("index") != index:
            raise ValueError("invalid_embedding_response")
        if not is_valid_embedding_vector(raw_vector, dimension=EMBEDDING_DIMENSION):
            raise ValueError("invalid_embedding_response")
        vectors.append([float(component) for component in raw_vector])
    return vectors[0], vectors[1]


def _cosine_similarity(vector_a: list[float], vector_b: list[float]) -> float:
    norm_a = math.hypot(*vector_a)
    norm_b = math.hypot(*vector_b)
    if not math.isfinite(norm_a) or not math.isfinite(norm_b) or norm_a <= 0 or norm_b <= 0:
        raise BusinessError(
            ErrorCode.BINDING_FAILED,
            "Embedding playground vectors are invalid",
        )
    similarity = math.fsum(
        (left / norm_a) * (right / norm_b)
        for left, right in zip(vector_a, vector_b, strict=True)
    )
    if not math.isfinite(similarity):
        raise BusinessError(
            ErrorCode.BINDING_FAILED,
            "Embedding playground vectors are invalid",
        )
    return max(-1.0, min(1.0, similarity))


def _decision_for(
    snapshot: _PlaygroundSnapshot,
    similarity: float,
) -> Literal["auto_duplicate", "similar_candidate", "below_candidate_threshold"]:
    score = Decimal(str(similarity))
    if score >= snapshot.auto_duplicate_threshold:
        return "auto_duplicate"
    if score >= snapshot.similar_candidate_threshold:
        return "similar_candidate"
    return "below_candidate_threshold"


def _notice_for(
    decision: Literal["auto_duplicate", "similar_candidate", "below_candidate_threshold"],
    similarity: float,
    thresholds: EmbeddingSimilarityThresholdsDto,
) -> str:
    if decision == "auto_duplicate":
        return (
            f"两个样本相似度 {similarity:.3f} ≥ {thresholds.auto_duplicate:.4f}，"
            "仅试算，未执行去重。此模型版本尚无阈值校准记录。"
        )
    if decision == "similar_candidate":
        return (
            f"两个样本相似度 {similarity:.3f}，处于 "
            f"[{thresholds.similar_candidate:.4f}, {thresholds.auto_duplicate:.4f})，"
            "仅建议复核，未写入复核队列。此模型版本尚无阈值校准记录。"
        )
    return (
        f"两个样本相似度 {similarity:.3f} < {thresholds.similar_candidate:.4f}，"
        "不代表整库无重复。此模型版本尚无阈值校准记录。"
    )


_embedding_playground_service = EmbeddingPlaygroundService()


def get_embedding_playground_service() -> EmbeddingPlaygroundService:
    return _embedding_playground_service
