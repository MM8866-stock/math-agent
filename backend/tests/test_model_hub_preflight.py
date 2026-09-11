"""A9：模型服务中心迁移与出站预检必须保持只读、脱敏且不推理。"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from app.models import (
    ModelBinding,
    ModelBindingReference,
    ModelBindingStatus,
    ModelCallAttempt,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
)


pytestmark = pytest.mark.usefixtures("clean_business_tables")


async def _seed_provider_binding(
    db_session,
    *,
    api_base_url: str = "https://api.example.test/v1",
    revoked: bool = False,
) -> tuple[ModelProvider, ModelProviderRevision, ModelBinding]:
    actor_id = uuid.uuid4()
    provider = ModelProvider(
        display_name=f"preflight-provider-{uuid.uuid4()}",
        provider_type="openai-compatible",
        api_base_url=api_base_url,
        api_key_ciphertext=b"preflight-secret-canary",
        api_key_mask="****nary",
        is_enabled=True,
        created_by=actor_id,
        updated_by=actor_id,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=actor_id,
        revoked_at=datetime.now(timezone.utc) if revoked else None,
    )
    db_session.add(revision)
    await db_session.flush()
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="preflight-model",
        parameters={"api_path": "/embeddings"},
        embedding_version=f"preflight:{uuid.uuid4()}",
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=actor_id,
        updated_by=actor_id,
    )
    db_session.add(binding)
    await db_session.flush()
    control = await db_session.get(ModelPurposeControl, "question_embedding")
    assert control is not None
    control.mode = "managed"
    control.generation = 1
    control.active_binding_id = binding.id
    await db_session.commit()
    return provider, revision, binding


@pytest.mark.asyncio
async def test_preflight_is_read_only_and_never_resolves_or_infers_by_default(
    db_session,
):
    from app.services.settings.hub_preflight import run_model_hub_preflight

    await _seed_provider_binding(db_session)
    before = int(
        await db_session.scalar(select(func.count()).select_from(ModelCallAttempt)) or 0
    )

    async def forbidden(*_args, **_kwargs):
        raise AssertionError("default preflight must not connect to a provider")

    report = await run_model_hub_preflight(
        db_session,
        target_resolver=forbidden,
        tls_checker=forbidden,
    )

    after = int(
        await db_session.scalar(select(func.count()).select_from(ModelCallAttempt)) or 0
    )
    serialized = json.dumps(report, ensure_ascii=False)
    assert report["status"] == "ready"
    assert report["read_only"] is True
    assert report["model_capability_tested"] is False
    assert report["network_check"] == "not_requested"
    assert report["targets"][0]["resolution"] == "not_checked"
    assert report["targets"][0]["tls"] == "not_checked"
    assert "https://api.example.test/v1" not in serialized
    assert "preflight-secret-canary" not in serialized
    assert before == after


@pytest.mark.asyncio
async def test_preflight_reports_revision_and_reference_mismatch_without_raw_config(
    db_session,
):
    from app.services.settings.hub_preflight import run_model_hub_preflight

    provider, revision, binding = await _seed_provider_binding(db_session, revoked=True)
    other_revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=2,
        provider_type=provider.provider_type,
        api_base_url="https://api.example.test/v1",
        api_key_ciphertext=b"another-preflight-secret",
        api_key_mask="****ther",
        created_by=provider.created_by,
    )
    db_session.add(other_revision)
    await db_session.flush()
    db_session.add(
        ModelBindingReference(
            binding_id=binding.id,
            provider_revision_id=other_revision.id,
            owner_type="import_job",
            owner_id=uuid.uuid4(),
            execution_token=uuid.uuid4(),
        )
    )
    await db_session.commit()

    report = await run_model_hub_preflight(db_session)
    codes = {item["code"] for item in report["anomalies"]}
    serialized = json.dumps(report, ensure_ascii=False)

    assert report["status"] == "attention_required"
    assert {"ACTIVE_BINDING_REVOKED_REVISION", "REFERENCE_REVISION_MISMATCH"} <= codes
    assert "another-preflight-secret" not in serialized
    assert "https://api.example.test/v1" not in serialized


@pytest.mark.asyncio
async def test_network_check_only_resolves_and_performs_a_tls_handshake(db_session):
    from app.clients.provider_targets import ValidatedTarget
    from app.services.settings.hub_preflight import (
        TlsHandshakeResult,
        run_model_hub_preflight,
    )

    await _seed_provider_binding(db_session)
    calls: list[str] = []

    async def resolve(reference: str):
        calls.append(f"resolve:{reference}")
        return ValidatedTarget(
            api_url="https://api.example.test/v1",
            hostname="api.example.test",
            port=443,
            addresses=("93.184.216.34",),
        )

    async def tls(target: ValidatedTarget):
        calls.append(f"tls:{target.hostname}")
        return TlsHandshakeResult(status="succeeded", latency_ms=7)

    report = await run_model_hub_preflight(
        db_session,
        check_network=True,
        target_resolver=resolve,
        tls_checker=tls,
    )

    assert report["status"] == "ready"
    assert report["network_check"] == "dns_and_tls_only"
    assert report["model_capability_tested"] is False
    assert report["targets"][0]["resolution"] == "resolved"
    assert report["targets"][0]["tls"] == "succeeded"
    assert report["targets"][0]["latency_ms"] == 7
    assert calls == ["resolve:https://api.example.test/v1", "tls:api.example.test"]


def test_cli_preflight_emits_safe_json_and_forwards_network_flag(monkeypatch, capsys):
    from app import cli

    class FakeSessionFactory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_args):
            return False

    calls: list[bool] = []

    async def preflight(_session, *, check_network: bool):
        calls.append(check_network)
        return {
            "status": "ready",
            "read_only": True,
            "model_capability_tested": False,
        }

    monkeypatch.setattr(cli, "AsyncSessionLocal", FakeSessionFactory())
    monkeypatch.setattr(cli, "run_model_hub_preflight", preflight)

    assert cli.main(["model-hub-preflight", "--check-network"]) == 0
    assert json.loads(capsys.readouterr().out)["read_only"] is True
    assert calls == [True]


def test_preflight_rejects_multiple_alembic_version_rows():
    from app.services.settings.hub_preflight import _migration_summary

    summary, index = _migration_summary(
        ("0024_candidate_stale_idx", "0031_llm_binding_fallbacks")
    )

    assert index == -1
    assert summary["status"] == "invalid_metadata"
    assert summary["observed_revision"] == "multiple"
    assert summary["version_row_count"] == 2


@pytest.mark.parametrize(
    "revision", ("0030_diagnostic_reserved_lease", "0031_llm_binding_fallbacks", "0032_production_split_budget", "0033_import_split_windows")
)
def test_preflight_requires_split_checkpoints_and_model_metrics_schema(revision):
    from app.services.settings.hub_preflight import _migration_summary

    summary, index = _migration_summary((revision,))

    assert index >= 0
    assert summary == {
        "status": "upgrade_required",
        "observed_revision": revision,
        "version_row_count": 1,
        "minimum_revision": "0034_model_metrics_indexes",
    }


def test_cli_preflight_hides_unexpected_error_details(monkeypatch, capsys):
    from app import cli

    async def preflight(_session, *, check_network: bool):
        del check_network
        raise RuntimeError("secret-url-and-database-details")

    class FakeSessionFactory:
        def __call__(self):
            return self

        async def __aenter__(self):
            return object()

        async def __aexit__(self, *_args):
            return False

    monkeypatch.setattr(cli, "AsyncSessionLocal", FakeSessionFactory())
    monkeypatch.setattr(cli, "run_model_hub_preflight", preflight)

    assert cli.main(["model-hub-preflight"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == "error=INTERNAL_ERROR"
    assert "secret-url-and-database-details" not in captured.err
