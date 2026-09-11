"""A8：向量相似度沙盒的快照、纯度和诊断边界。"""

from __future__ import annotations

import asyncio
import math
import uuid
from datetime import datetime, timezone
from decimal import Decimal

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL
from app.clients.provider_gateway import BoundedResponse
from app.config import settings
from app.models import (
    DiagnosticBudgetAttempt,
    ModelBinding,
    ModelBindingStatus,
    ModelCallAttempt,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    ReviewPolicy,
)
from app.schemas.model_hub import EmbeddingSimilarityRequest
from app.services.secrets import encrypt_secret
from app.services.settings.diagnostic_limits import DiagnosticPermit
from app.services.settings.playground import EmbeddingPlaygroundService
from app.utils.errors import BusinessError, ErrorCode, http_status_for
import app.services.settings.playground as playground


pytestmark = pytest.mark.usefixtures("clean_business_tables")


class RecordingGateway:
    def __init__(self, payload: object) -> None:
        self.payload = payload
        self.calls = 0
        self.request_payload: object | None = None

    async def request(
        self,
        _target: object,
        operation: str,
        payload: object,
        _credential: str,
        _deadline: float,
        *,
        api_path: str | None = None,
        telemetry=None,
        telemetry_attempt_id: uuid.UUID | None = None,
    ) -> BoundedResponse:
        assert operation == "embedding"
        assert api_path == "/embeddings"
        self.calls += 1
        self.request_payload = payload
        if telemetry is not None:
            telemetry.record(
                attempt_id=telemetry_attempt_id or uuid.uuid4(),
                status="succeeded",
                duration_ms=3,
                token_usage=None,
                usage_estimated=True,
            )
        return BoundedResponse(status_code=200, payload=self.payload, response_bytes=128)


class RecordingLimiter:
    def __init__(self) -> None:
        self.acquired = 0
        self.released = 0

    def acquire(self, *, actor_id, client_ip, deadline):
        del actor_id, client_ip
        self.acquired += 1
        return DiagnosticPermit(
            owner_token=uuid.uuid4(),
            deadline=deadline,
            lease_until=deadline,
        )

    def refresh(self, _permit: DiagnosticPermit) -> bool:
        return True

    def release(self, _permit: DiagnosticPermit) -> bool:
        self.released += 1
        return True


def _actor() -> Identity:
    return Identity(user_id=uuid.uuid4(), role=UserRole.admin)


def _vector(*, first: float, second: float = 0.0) -> list[float]:
    return [first, second, *([0.0] * (EMBEDDING_DIMENSION - 2))]


def _similarity_payload(score: float) -> dict[str, object]:
    return {
        "data": [
            {"index": 0, "embedding": _vector(first=1.0)},
            {
                "index": 1,
                "embedding": _vector(
                    first=score,
                    second=math.sqrt(1 - score ** 2),
                ),
            },
        ]
    }


async def _seed_binding(
    db_session,
    monkeypatch,
    *,
    binding_status: ModelBindingStatus = ModelBindingStatus.active,
    policy_version: int = 5,
    similar_threshold: str = "0.9200",
    auto_threshold: str = "0.9800",
    provider_enabled: bool = True,
    revision_revoked: bool = False,
    config_version: int = 3,
    max_input_tokens: int = 8192,
    batch_token_budget: int = 16384,
) -> ModelBinding:
    monkeypatch.setattr(
        settings,
        "MODEL_SECRET_ENCRYPTION_KEY",
        Fernet.generate_key().decode(),
    )
    actor = _actor()
    provider = ModelProvider(
        display_name=f"playground-provider-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.example.test/v1",
        api_key_ciphertext=encrypt_secret("sk-playground-secret-canary"),
        api_key_mask="****nary",
        is_enabled=provider_enabled,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=actor.user_id,
        revoked_at=datetime.now(timezone.utc) if revision_revoked else None,
    )
    db_session.add(revision)
    await db_session.flush()
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=EMBEDDING_MODEL,
        parameters={
            "dimension": EMBEDDING_DIMENSION,
            "encoding_format": "float",
            "batch_size": 16,
            "max_concurrency": 1,
            "timeout_seconds": 30,
            "max_attempts": 1,
            "max_input_tokens": max_input_tokens,
            "batch_token_budget": batch_token_budget,
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
        },
        embedding_version=f"question-v1:binding:{uuid.uuid4()}",
        config_version=config_version,
        status=binding_status,
        is_enabled=True,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    db_session.add(binding)
    if await db_session.scalar(select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True))) is None:
        db_session.add(
            ReviewPolicy(
                version=policy_version,
                auto_approve_enabled=True,
                auto_approve_min_confidence=Decimal("0.9500"),
                provisional_min_confidence=Decimal("0.8000"),
                random_sample_rate=Decimal("0.1000"),
                similar_candidate_threshold=Decimal(similar_threshold),
                auto_duplicate_threshold=Decimal(auto_threshold),
                is_current=True,
                created_by=actor.user_id,
            )
        )
    await db_session.flush()
    control = await db_session.get(ModelPurposeControl, "question_embedding")
    assert control is not None
    if binding_status is ModelBindingStatus.active:
        control.mode = "managed"
        control.active_binding_id = binding.id
        control.generation = 1
    await db_session.commit()
    return binding


async def _business_counts(db_session) -> tuple[int, int, int]:
    counts: list[int] = []
    for model in (Question, QuestionCandidate, QuestionEmbedding):
        counts.append(int(await db_session.scalar(select(func.count()).select_from(model)) or 0))
    return counts[0], counts[1], counts[2]


@pytest.mark.asyncio
async def test_similarity_uses_fixed_binding_and_policy_without_writing_business_data(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(db_session, monkeypatch)
    gateway = RecordingGateway(_similarity_payload(0.942))
    original_counts = await _business_counts(db_session)
    service = EmbeddingPlaygroundService()

    result = await service.evaluate_similarity(
        db_session,
        body=EmbeddingSimilarityRequest(
            binding_id=binding.id,
            text_a="第 1 题：求 x。\n答案：playground-secret-canary-a",
            text_b="第 2 题：求 x。\n答案：playground-secret-canary-b",
        ),
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip="203.0.113.10",
    )

    assert result.binding_id == binding.id
    assert result.model_name == EMBEDDING_MODEL
    assert result.config_version == binding.config_version
    assert result.policy_version == 5
    assert result.evaluation_only is True
    assert result.decision == "similar_candidate"
    assert result.thresholds.similar_candidate == pytest.approx(0.92)
    assert result.thresholds.auto_duplicate == pytest.approx(0.98)
    assert result.dimensions == EMBEDDING_DIMENSION
    assert result.is_calibrated is False
    assert gateway.calls == 1
    assert isinstance(gateway.request_payload, dict)
    assert "playground-secret-canary" not in str(gateway.request_payload["input"])
    assert await _business_counts(db_session) == original_counts
    attempts = (await db_session.scalars(select(ModelCallAttempt))).all()
    assert len(attempts) == 1
    assert attempts[0].operation == "embedding_playground"
    from app.models import ModelCallOutcome
    outcome = await db_session.get(ModelCallOutcome, attempts[0].logical_call_id)
    assert outcome is not None and outcome.status == "succeeded"
    assert "playground-secret-canary" not in str(attempts[0].__dict__)


@pytest.mark.asyncio
async def test_similarity_uses_unrounded_current_policy_thresholds(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(
        db_session,
        monkeypatch,
        policy_version=9,
        similar_threshold="0.9421",
    )
    result = await EmbeddingPlaygroundService().evaluate_similarity(
        db_session,
        body=EmbeddingSimilarityRequest(
            binding_id=binding.id,
            text_a="x + 1 = 2",
            text_b="x + 1 = 2",
        ),
        actor=_actor(),
        gateway=RecordingGateway(_similarity_payload(0.942)),
        diagnostic_limiter=None,
        client_ip=None,
    )

    assert result.policy_version == 9
    assert result.similarity == pytest.approx(0.942)
    assert result.decision == "below_candidate_threshold"
    assert result.thresholds.similar_candidate == pytest.approx(0.9421)


@pytest.mark.asyncio
async def test_similarity_rejects_invalid_vectors_and_disabled_snapshots_without_a_score(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(db_session, monkeypatch)
    zero_payload = {
        "data": [
            {"index": 0, "embedding": _vector(first=0.0)},
            {"index": 1, "embedding": _vector(first=1.0)},
        ]
    }
    gateway = RecordingGateway(zero_payload)
    with pytest.raises(BusinessError) as invalid_vector:
        await EmbeddingPlaygroundService().evaluate_similarity(
            db_session,
            body=EmbeddingSimilarityRequest(
                binding_id=binding.id,
                text_a="a",
                text_b="b",
            ),
            actor=_actor(),
            gateway=gateway,
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert "playground-secret-canary" not in invalid_vector.value.message
    assert gateway.calls == 1

    disabled = await _seed_binding(
        db_session,
        monkeypatch,
        provider_enabled=False,
        config_version=4,
        binding_status=ModelBindingStatus.draft,
    )
    disabled_gateway = RecordingGateway(_similarity_payload(0.942))
    with pytest.raises(BusinessError):
        await EmbeddingPlaygroundService().evaluate_similarity(
            db_session,
            body=EmbeddingSimilarityRequest(
                binding_id=disabled.id,
                text_a="a",
                text_b="b",
            ),
            actor=_actor(),
            gateway=disabled_gateway,
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert disabled_gateway.calls == 0


@pytest.mark.asyncio
async def test_similarity_reserves_and_settles_a_diagnostic_attempt(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(db_session, monkeypatch)
    limiter = RecordingLimiter()

    await EmbeddingPlaygroundService().evaluate_similarity(
        db_session,
        body=EmbeddingSimilarityRequest(
            binding_id=binding.id,
            text_a="x = 1",
            text_b="x = 2",
        ),
        actor=_actor(),
        gateway=RecordingGateway(_similarity_payload(0.942)),
        diagnostic_limiter=limiter,
        client_ip="203.0.113.11",
    )

    attempts = (await db_session.scalars(select(DiagnosticBudgetAttempt))).all()
    assert len(attempts) == 1
    assert attempts[0].state == "settled"
    assert attempts[0].reserved_units > 0
    assert limiter.acquired == limiter.released == 1


@pytest.mark.asyncio
async def test_similarity_api_hides_invalid_body_values_and_returns_snapshot_metadata(
    client,
    db_session,
    monkeypatch,
):
    from app.main import app
    from app.services.settings.diagnostic_limits import get_diagnostic_limiter
    from app.services.settings.model_providers import get_model_http_gateway

    binding = await _seed_binding(db_session, monkeypatch)
    app.dependency_overrides[get_model_http_gateway] = lambda: RecordingGateway(
        _similarity_payload(0.942)
    )
    app.dependency_overrides[get_diagnostic_limiter] = lambda: None

    response = await client.post(
        "/api/v1/settings/playground/embedding-similarity",
        json={"binding_id": str(binding.id), "text_a": "a", "text_b": "b"},
    )

    assert response.status_code == 200
    assert response.json()["binding_id"] == str(binding.id)
    assert response.json()["evaluation_only"] is True
    assert response.json()["decision"] == "similar_candidate"

    invalid = await client.post(
        "/api/v1/settings/playground/embedding-similarity",
        json={"binding_id": str(binding.id), "text_a": "x" * 4001, "text_b": "b"},
    )
    assert invalid.status_code == 422
    assert "x" * 80 not in invalid.text


@pytest.mark.asyncio
async def test_similarity_allows_a_fixed_draft_binding(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(
        db_session,
        monkeypatch,
        binding_status=ModelBindingStatus.draft,
    )

    result = await EmbeddingPlaygroundService().evaluate_similarity(
        db_session,
        body=EmbeddingSimilarityRequest(
            binding_id=binding.id,
            text_a="草稿题目 A",
            text_b="草稿题目 B",
        ),
        actor=_actor(),
        gateway=RecordingGateway(_similarity_payload(0.942)),
        diagnostic_limiter=None,
        client_ip=None,
    )

    assert result.binding_id == binding.id
    assert result.config_version == binding.config_version


@pytest.mark.asyncio
async def test_similarity_rejects_combined_conservative_input_limit_before_gateway(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(db_session, monkeypatch)
    gateway = RecordingGateway(_similarity_payload(0.942))

    with pytest.raises(BusinessError) as rejected:
        await EmbeddingPlaygroundService().evaluate_similarity(
            db_session,
            body=EmbeddingSimilarityRequest(
                binding_id=binding.id,
                text_a="你" * 4000,
                text_b="b",
            ),
            actor=_actor(),
            gateway=gateway,
            diagnostic_limiter=None,
            client_ip=None,
        )

    assert rejected.value.code is ErrorCode.VALIDATION_ERROR
    assert gateway.calls == 0


@pytest.mark.asyncio
async def test_similarity_total_deadline_covers_snapshot_work(
    db_session,
    monkeypatch,
):
    binding = await _seed_binding(db_session, monkeypatch)
    original_load_snapshot = playground._load_snapshot

    async def delayed_load_snapshot(*args, **kwargs):
        await asyncio.sleep(0.5)
        return await original_load_snapshot(*args, **kwargs)

    monkeypatch.setattr(playground, "_PLAYGROUND_TOTAL_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(playground, "_load_snapshot", delayed_load_snapshot)

    with pytest.raises(BusinessError) as timed_out:
        await EmbeddingPlaygroundService().evaluate_similarity(
            db_session,
            body=EmbeddingSimilarityRequest(
                binding_id=binding.id,
                text_a="a",
                text_b="b",
            ),
            actor=_actor(),
            gateway=RecordingGateway(_similarity_payload(0.942)),
            diagnostic_limiter=None,
            client_ip=None,
        )

    assert timed_out.value.code is ErrorCode.UPSTREAM_TIMEOUT
    assert http_status_for(timed_out.value.code) == 504


@pytest.mark.asyncio
async def test_similarity_maps_upstream_http_failure_to_safe_502(
    db_session,
    monkeypatch,
):
    class FailingGateway:
        async def request(self, *_args, **_kwargs):
            request = httpx.Request("POST", "https://model-provider.invalid/embeddings")
            raise httpx.HTTPStatusError(
                "upstream body is intentionally not exposed",
                request=request,
                response=httpx.Response(502, request=request),
            )

    binding = await _seed_binding(db_session, monkeypatch)
    with pytest.raises(BusinessError) as failed:
        await EmbeddingPlaygroundService().evaluate_similarity(
            db_session,
            body=EmbeddingSimilarityRequest(
                binding_id=binding.id,
                text_a="a",
                text_b="b",
            ),
            actor=_actor(),
            gateway=FailingGateway(),
            diagnostic_limiter=None,
            client_ip=None,
        )

    assert failed.value.code is ErrorCode.UPSTREAM_ERROR
    assert http_status_for(failed.value.code) == 502
