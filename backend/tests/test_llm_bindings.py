"""B1 LLM binding lifecycle tests using the isolated PostgreSQL fixture."""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models.audit_event import AuditEvent
from app.models.import_batch import ImportBatch
from app.models.import_job import ImportJob, ImportJobStatus, ImportJobType
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_binding_reference import ModelBindingReference
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.models.model_purpose_control import ModelPurposeControl
from app.models.paper import Paper
from app.schemas.model_hub import (
    LLM_ANALYZER_PURPOSE,
    LLM_AUDITOR_PURPOSE,
    LlmAnalyzerDraftCreate,
    LlmAuditorDraftCreate,
    ModelBindingActivateRequest,
)
from app.services.secrets import encrypt_secret
from app.services.imports.llm_snapshot import freeze_llm_snapshot
from app.services.settings.llm_bindings import (
    activate_llm_binding,
    create_llm_binding_draft,
    load_llm_execution_target,
    list_llm_binding_purposes,
    test_llm_binding as run_llm_binding_test,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal


ADMIN = Identity(
    user_id=uuid.UUID("00000000-0000-0000-0000-000000000021"),
    role=UserRole.admin,
)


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


class FakeChatGateway:
    def __init__(self, responses: list[dict[str, object]]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, object]] = []

    async def request(
        self,
        _api_url: str,
        operation: str,
        payload: dict[str, object],
        _credential: str,
        _deadline: float,
        *,
        telemetry,
        telemetry_attempt_id: uuid.UUID,
    ):
        self.calls.append(payload)
        assert operation == "chat"
        assert payload["response_format"] == {"type": "json_object"}
        telemetry.record(
            attempt_id=telemetry_attempt_id,
            status="succeeded",
            duration_ms=1,
            token_usage=11,
            usage_estimated=False,
        )
        return SimpleNamespace(payload=self.responses.pop(0))


async def _seed_provider(session, *, name: str) -> ModelProvider:
    provider = ModelProvider(
        display_name=name,
        provider_type="openai_compatible",
        api_base_url="https://llm.example/v1",
        api_key_ciphertext=encrypt_secret("test-llm-key"),
        api_key_mask="****-key",
        is_enabled=True,
        version=1,
        created_by=ADMIN.user_id,
        updated_by=ADMIN.user_id,
    )
    session.add(provider)
    await session.flush()
    session.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=ADMIN.user_id,
        )
    )
    await session.flush()
    return provider


@pytest.mark.asyncio
async def test_analyzer_fallback_lifecycle_requires_both_safe_probes(
    clean_business_tables,
    monkeypatch,
):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    async with TestSessionLocal() as session:
        primary = await _seed_provider(session, name="llm-primary")
        fallback = await _seed_provider(session, name="llm-fallback")
        draft = await create_llm_binding_draft(
            session,
            purpose=LLM_ANALYZER_PURPOSE,
            body=LlmAnalyzerDraftCreate.model_validate(
                {
                    "provider_id": primary.id,
                    "model_name": "primary-model",
                    "fallback": {
                        "provider_id": fallback.id,
                        "model_name": "fallback-model",
                    },
                    "fallback_data_transfer_authorized": True,
                }
            ),
            actor=ADMIN,
        )
        await session.commit()

        assert draft.fallback is not None
        stored = await session.get(ModelBinding, draft.id)
        assert stored is not None
        assert stored.embedding_version == f"none:{LLM_ANALYZER_PURPOSE}:{stored.id}"
        assert "api_key" not in draft.model_dump_json()

        gateway = FakeChatGateway([_split_probe_payload(), _split_probe_payload()])
        tested = await run_llm_binding_test(
            session,
            binding_id=draft.id,
            expected_version=draft.config_version,
            actor=ADMIN,
            gateway=gateway,
        )
        assert tested.status == ModelBindingStatus.ready.value
        assert len(gateway.calls) == 2
        assert all("test-llm-key" not in json.dumps(call) for call in gateway.calls)
        assert all(call["max_tokens"] == 2048 for call in gateway.calls)

        attempts = list(
            (await session.scalars(select(ModelCallAttempt))).all()
        )
        assert len(attempts) == 2
        from app.models import ModelCallOutcome
        outcomes = list(await session.scalars(select(ModelCallOutcome).where(ModelCallOutcome.binding_id == draft.id)))
        assert len(outcomes) == 2
        assert all(row.status == "succeeded" and row.operation == "binding_test" for row in outcomes)
        evidence = await session.scalar(
            select(AuditEvent.evidence)
            .where(
                AuditEvent.entity_id == draft.id,
                AuditEvent.action == "model_binding.test_succeeded",
            )
            .order_by(AuditEvent.created_at.desc())
        )
        assert evidence is not None
        assert len(evidence["llm_config_hash"]) == 64
        assert "test-llm-key" not in json.dumps(evidence)

        purposes = await list_llm_binding_purposes(session)
        loaded = next(item for item in purposes if item.purpose == LLM_ANALYZER_PURPOSE)
        probe = loaded.ready.model_dump(mode="json").get("last_probe")
        assert probe is not None
        assert probe["operation"] == "binding_test"
        assert probe["status"] == "succeeded"
        assert probe["provider_revision_id"] == str(draft.provider_revision_id)
        assert probe["duration_ms"] >= 0
        assert probe["tested_at"]
        assert set(probe) == {
            "operation", "status", "provider_revision_id", "duration_ms", "tested_at"
        }

        activated = await session.run_sync(
            lambda sync_db: activate_llm_binding(
                sync_db,
                draft.id,
                body=ModelBindingActivateRequest(
                    version=draft.config_version,
                    expected_generation=0,
                    expected_active_binding_id=None,
                    idempotency_key="activate-llm-analyzer-v1",
                ),
                actor=ADMIN,
            )
        )
        await session.commit()
        control = await session.get(ModelPurposeControl, LLM_ANALYZER_PURPOSE)
        assert activated["generation"] == 1
        assert control is not None and control.active_binding_id == draft.id
        assert control.mode == "managed"

        batch = ImportBatch(
            created_by=ADMIN.user_id,
            source="local_upload",
            input_payload={},
        )
        paper = Paper(paper_title="LLM snapshot paper", source_provider="local_upload")
        session.add_all([batch, paper])
        await session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
            stage_inputs={"split_strategy": "llm"},
        )
        session.add(job)
        await session.flush()
        snapshot = await session.run_sync(
            lambda sync_db: freeze_llm_snapshot(
                sync_db,
                job.id,
                LLM_ANALYZER_PURPOSE,
            )
        )
        await session.commit()
        assert snapshot.binding_id == draft.id
        assert "test-llm-key" not in json.dumps(snapshot.to_stage_state())
        # Execution obtains credentials only through an independent, short
        # read session.  The public target hides them from normal diagnostics
        # and closes that transaction before any gateway HTTP request can run.
        async with TestSessionLocal() as execution_session:
            primary_target = await load_llm_execution_target(
                execution_session,
                snapshot,
            )
            assert primary_target.model == "primary-model"
            assert primary_target.endpoint == "https://llm.example/v1"
            assert primary_target.api_key == "test-llm-key"
            assert "test-llm-key" not in repr(primary_target)
            assert not execution_session.in_transaction()

            fallback_target = await load_llm_execution_target(
                execution_session,
                snapshot,
                use_fallback=True,
            )
            assert fallback_target.model == "fallback-model"
            assert fallback_target.is_fallback is True
            assert fallback_target.api_key == "test-llm-key"
            assert "test-llm-key" not in repr(fallback_target)
            assert not execution_session.in_transaction()

        # A configured deployment target with auth_mode=none deliberately has
        # an empty encrypted credential.  Loading a frozen LLM target must not
        # mistake that supported configuration for a missing bearer secret.
        monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [{
            "target_id": "local-ollama",
            "scheme": "http",
            "hostname": "127.0.0.1",
            "port": 11434,
            "base_path": "/v1",
            "allowed_operations": ["models", "embedding", "chat"],
            "resolver": "system",
            "allowed_addresses": ["127.0.0.1"],
            "auth_mode": "none",
        }])
        revision = await session.get(ModelProviderRevision, snapshot.provider_revision_id)
        assert revision is not None
        revision.api_base_url = "target://local-ollama"
        revision.api_key_ciphertext = encrypt_secret("")
        await session.commit()
        async with TestSessionLocal() as execution_session:
            no_auth_target = await load_llm_execution_target(execution_session, snapshot)
            assert no_auth_target.endpoint == "target://local-ollama"
            assert no_auth_target.api_key == ""
            assert not execution_session.in_transaction()
        await session.refresh(job)
        assert job.stage_inputs["llm_binding_snapshot"]["binding_id"] == str(draft.id)
        reference = await session.scalar(
            select(ModelBindingReference).where(
                ModelBindingReference.owner_id == job.id,
                ModelBindingReference.binding_id == draft.id,
            )
        )
        assert reference is not None


@pytest.mark.asyncio
async def test_fallback_probe_failure_leaves_binding_failed(
    clean_business_tables,
    monkeypatch,
):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    async with TestSessionLocal() as session:
        primary = await _seed_provider(session, name="llm-failing-primary")
        fallback = await _seed_provider(session, name="llm-failing-fallback")
        draft = await create_llm_binding_draft(
            session,
            purpose=LLM_ANALYZER_PURPOSE,
            body=LlmAnalyzerDraftCreate.model_validate(
                {
                    "provider_id": primary.id,
                    "model_name": "primary-model",
                    "fallback": {
                        "provider_id": fallback.id,
                        "model_name": "fallback-model",
                    },
                    "fallback_data_transfer_authorized": True,
                }
            ),
            actor=ADMIN,
        )
        await session.commit()
        gateway = FakeChatGateway([_split_probe_payload(), {"choices": []}])

        tested = await run_llm_binding_test(
            session,
            binding_id=draft.id,
            expected_version=draft.config_version,
            actor=ADMIN,
            gateway=gateway,
        )
        assert tested.status == ModelBindingStatus.failed.value
        assert len(gateway.calls) == 2
        evidence = await session.scalar(
            select(AuditEvent.evidence)
            .where(
                AuditEvent.entity_id == draft.id,
                AuditEvent.action == "model_binding.test_failed",
            )
            .order_by(AuditEvent.created_at.desc())
        )
        assert evidence is not None
        assert str(evidence["failure_reason"]).startswith("fallback_")


@pytest.mark.asyncio
async def test_auditor_has_no_fallback_and_mineru_is_read_only(
    clean_business_tables,
    monkeypatch,
):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    async with TestSessionLocal() as session:
        provider = await _seed_provider(session, name="llm-auditor")
        auditor = await create_llm_binding_draft(
            session,
            purpose=LLM_AUDITOR_PURPOSE,
            body=LlmAuditorDraftCreate.model_validate(
                {"provider_id": provider.id, "model_name": "audit-model"}
            ),
            actor=ADMIN,
        )
        assert auditor.fallback is None
        with pytest.raises(BusinessError) as exc_info:
            await create_llm_binding_draft(
                session,
                purpose="mineru_ocr",
                body=None,
                actor=ADMIN,
            )
        assert exc_info.value.code is ErrorCode.PURPOSE_READ_ONLY
