from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.models.model_binding import ModelBindingStatus
from app.services.imports.llm_snapshot import (
    LLM_ANALYZER_PURPOSE,
    LLM_AUDITOR_PURPOSE,
    LLM_SNAPSHOT_KEY,
    LegacyLlmSelection,
    LlmBindingSnapshot,
    freeze_llm_snapshot,
    select_llm_snapshot,
)
from app.services.settings.purpose_controls import PurposeSelection
from app.utils.errors import BusinessError, ErrorCode


def _binding(*, purpose: str = LLM_ANALYZER_PURPOSE, parameters: dict | None = None):
    provider_revision_id = uuid.uuid4()
    prompt_version = (
        "model-hub-split-v1"
        if purpose == LLM_ANALYZER_PURPOSE
        else "model-hub-audit-v1"
    )
    output_schema_version = (
        "production-split-v1" if purpose == LLM_ANALYZER_PURPOSE else "audit-v1"
    )
    return SimpleNamespace(
        id=uuid.uuid4(),
        purpose=purpose,
        status=ModelBindingStatus.active,
        is_enabled=True,
        provider_id=uuid.uuid4(),
        provider_revision_id=provider_revision_id,
        config_version=3,
        model_name="test-model",
        parameters=parameters
        or {
            "schema_version": 1,
            "temperature": 0.1,
            "max_tokens": 4096,
            "timeout_seconds": 30,
            "response_format": {"type": "json_object"},
            "prompt_version": prompt_version,
            "output_schema_version": output_schema_version,
        },
    )


def _revision(provider_id: uuid.UUID, revision_id: uuid.UUID | None = None):
    return SimpleNamespace(
        id=revision_id or uuid.uuid4(), provider_id=provider_id, provider_version=7
    )


def test_llm_snapshot_is_secret_free_and_round_trips():
    binding = _binding()
    revision = _revision(binding.provider_id, binding.provider_revision_id)

    snapshot = LlmBindingSnapshot.from_models(binding, revision)
    state = snapshot.to_stage_state()

    assert state == {
        "purpose": "llm_analyzer",
        "binding_id": str(binding.id),
        "config_version": 3,
        "provider_revision_id": str(revision.id),
        "provider_revision_version": 7,
        "model": "test-model",
        "parameters": {
            "schema_version": 1,
            "temperature": 0.1,
            "max_tokens": 4096,
            "timeout_seconds": 30,
            "response_format": {"type": "json_object"},
        },
        "prompt_version": "model-hub-split-v1",
        "output_schema_version": "production-split-v1",
    }
    assert LlmBindingSnapshot.from_stage_state(state) == snapshot


@pytest.mark.parametrize("sensitive_key", ["api_key", "api_url"])
def test_llm_snapshot_rejects_sensitive_parameter_values_by_key(sensitive_key: str):
    binding = _binding(parameters={
        "schema_version": 1,
        "temperature": 0.1,
        "max_tokens": 4096,
        "timeout_seconds": 30,
        "response_format": {"type": "json_object"},
        "prompt_version": "model-hub-split-v1",
        "output_schema_version": "production-split-v1",
        sensitive_key: "must-not-be-persisted",
    })

    with pytest.raises(BusinessError, match="sensitive"):
        LlmBindingSnapshot.from_models(
            binding, _revision(binding.provider_id, binding.provider_revision_id)
        )


def test_llm_snapshot_requires_primary_prompt_and_schema_versions():
    binding = _binding(parameters={"schema_version": 1})

    with pytest.raises(BusinessError, match="prompt or output schema"):
        LlmBindingSnapshot.from_models(
            binding, _revision(binding.provider_id, binding.provider_revision_id)
        )


def test_auditor_snapshot_rejects_any_fallback():
    binding = _binding(purpose=LLM_AUDITOR_PURPOSE)
    fallback = SimpleNamespace(
        provider_revision_id=uuid.uuid4(),
        model_name="fallback",
        parameters={"schema_version": 1},
        prompt_version="model-hub-split-v1",
        output_schema_version="production-split-v1",
    )

    with pytest.raises(BusinessError, match="fallback"):
        LlmBindingSnapshot.from_models(
            binding,
            _revision(binding.provider_id, binding.provider_revision_id),
            fallback,
            _revision(binding.provider_id, fallback.provider_revision_id),
        )


def test_new_calls_receive_an_explicit_legacy_selection_without_snapshot(monkeypatch):
    monkeypatch.setattr(
        "app.services.imports.llm_snapshot.resolve_purpose",
        lambda _db, purpose: PurposeSelection(
            purpose=purpose,
            mode="legacy",
            generation=4,
            binding_id=None,
            provider_revision_id=None,
        ),
    )

    selected = select_llm_snapshot(object(), LLM_ANALYZER_PURPOSE)

    assert selected == LegacyLlmSelection(purpose=LLM_ANALYZER_PURPOSE)


def test_freeze_rejects_an_existing_snapshot_for_a_different_llm_purpose():
    binding = _binding(purpose=LLM_ANALYZER_PURPOSE)
    snapshot = LlmBindingSnapshot.from_models(
        binding,
        _revision(binding.provider_id, binding.provider_revision_id),
    )
    job = SimpleNamespace(stage_inputs={LLM_SNAPSHOT_KEY: snapshot.to_stage_state()})

    class ExistingSnapshotDb:
        def get(self, _model, _job_id, **_kwargs):
            return job

    db = ExistingSnapshotDb()
    assert freeze_llm_snapshot(db, uuid.uuid4(), LLM_ANALYZER_PURPOSE) == snapshot

    with pytest.raises(BusinessError) as exc_info:
        freeze_llm_snapshot(db, uuid.uuid4(), LLM_AUDITOR_PURPOSE)

    assert exc_info.value.code is ErrorCode.VALIDATION_ERROR
