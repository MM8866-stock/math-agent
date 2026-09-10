"""HTTP contracts for B1 LLM binding drafts and purpose visibility."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet

from app.config import settings
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.services.secrets import encrypt_secret
from tests.conftest import USER_ID


def _split_probe_payload() -> dict[str, object]:
    return {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "schema_version": "production-split-v1",
                            "questions": [],
                            "shared_contexts": [],
                            "excluded_ranges": [],
                            "unmatched_answer_ranges": [],
                        }
                    )
                }
            }
        ]
    }


class _ApiChatGateway:
    def __init__(self) -> None:
        self.calls = 0

    async def request(
        self,
        _api_url,
        operation,
        _payload,
        _credential,
        _deadline,
        *,
        telemetry,
        telemetry_attempt_id,
    ):
        self.calls += 1
        assert operation == "chat"
        telemetry.record(
            attempt_id=telemetry_attempt_id,
            status="succeeded",
            duration_ms=1,
            token_usage=7,
            usage_estimated=False,
        )
        return SimpleNamespace(payload=_split_probe_payload())


async def _seed_provider(db_session, *, ciphertext: bytes = b"not-read-for-draft") -> ModelProvider:
    provider = ModelProvider(
        display_name=f"llm-api-{uuid.uuid4()}",
        provider_type="openai_compatible",
        api_base_url="https://llm.example/v1",
        api_key_ciphertext=ciphertext,
        api_key_mask="****draft",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    db_session.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        )
    )
    await db_session.commit()
    return provider


@pytest.mark.asyncio
async def test_llm_draft_endpoint_uses_strict_role_contract_and_read_only_mineru(
    client,
    db_session,
    clean_business_tables,
):
    provider = await _seed_provider(db_session)

    analyzer = await client.post(
        "/api/v1/settings/model-bindings/llm_analyzer/drafts",
        json={"provider_id": str(provider.id), "model_name": "split-model"},
    )
    assert analyzer.status_code == 201
    assert analyzer.json()["purpose"] == "llm_analyzer"
    assert analyzer.json()["prompt_version"] == "model-hub-split-v1"
    assert analyzer.json()["fallback"] is None

    invalid = await client.post(
        "/api/v1/settings/model-bindings/llm_auditor/drafts",
        json={
            "provider_id": str(provider.id),
            "model_name": "audit-model",
            "fallback": {"provider_id": str(provider.id), "model_name": "nope"},
        },
    )
    assert invalid.status_code == 422
    assert str(provider.id) not in invalid.text

    mineru = await client.post(
        "/api/v1/settings/model-bindings/mineru_ocr/drafts",
        json={"ignored": "body"},
    )
    assert mineru.status_code == 422
    assert mineru.json()["error"]["code"] == "PURPOSE_READ_ONLY"

    listed = await client.get("/api/v1/settings/model-bindings/llm")
    assert listed.status_code == 200
    purposes = {item["purpose"]: item for item in listed.json()}
    assert purposes["llm_analyzer"]["draft"]["id"] == analyzer.json()["id"]
    assert purposes["llm_auditor"]["versions"] == []


@pytest.mark.asyncio
async def test_llm_test_and_cas_activate_routes_use_the_managed_lifecycle(
    client,
    db_session,
    clean_business_tables,
    monkeypatch,
):
    from app.main import app
    from app.services.settings.model_providers import get_model_http_gateway
    from app.services.settings.runtime_selection import runtime_selection_cache

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = await _seed_provider(
        db_session,
        ciphertext=encrypt_secret("api-test-key", encryption_key=encryption_key),
    )
    gateway = _ApiChatGateway()
    app.dependency_overrides[get_model_http_gateway] = lambda: gateway
    monkeypatch.setattr(runtime_selection_cache, "invalidate", lambda *_args: None)
    monkeypatch.setattr(
        runtime_selection_cache,
        "publish_invalidation",
        lambda *_args: None,
    )
    try:
        draft = await client.post(
            "/api/v1/settings/model-bindings/llm_analyzer/drafts",
            json={"provider_id": str(provider.id), "model_name": "split-model"},
        )
        assert draft.status_code == 201

        tested = await client.post(
            f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
            json={"version": draft.json()["config_version"]},
        )
        assert tested.status_code == 200
        assert tested.json()["status"] == "ready"
        assert gateway.calls == 1

        activated = await client.post(
            f"/api/v1/settings/model-bindings/{draft.json()['id']}/activate",
            json={
                "version": draft.json()["config_version"],
                "expected_generation": 0,
                "expected_active_binding_id": None,
                "idempotency_key": "api-activate-llm-v1",
            },
        )
        assert activated.status_code == 200
        assert activated.json()["generation"] == 1
    finally:
        app.dependency_overrides.pop(get_model_http_gateway, None)
