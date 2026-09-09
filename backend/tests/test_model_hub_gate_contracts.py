"""Model hub gate regressions against real PostgreSQL and HTTP entry points."""

import uuid
from datetime import datetime, timezone

import pytest
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import ModelBindingReference, ModelProvider, ModelProviderRevision, ModelPurposeControl
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.services.questions.embeddings import EmbeddingRepositoryError, resolve_embedding_binding
from app.services.settings.binding_references import acquire_reference, check_reference, release_reference
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal, TEST_DB_SYNC_URL
from tests.test_embedding_repository import _seed_job
from tests.test_model_purpose_controls import ADMIN, _seed_provider_and_bindings


@pytest.fixture
def factory(clean_business_tables, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(settings, "MODEL_HUB_ENABLED", True)
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_a1_disabled_control_blocks_new_import_snapshot(factory):
    with factory() as db:
        _seed_job(db, candidate_count=1)
        control = db.get(ModelPurposeControl, "question_embedding")
        control.mode = "disabled"
        control.generation += 1
        db.commit()
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError):
            await freeze_embedding_binding_snapshot(db)


def test_a1_revoked_snapshot_revision_cannot_be_resolved_for_egress(factory):
    with factory() as db:
        _job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        revision = db.get(ModelProviderRevision, snapshot.provider_revision_id)
        revision.revoked_at = datetime.now(timezone.utc)
        db.commit()
    with factory() as db:
        with pytest.raises(EmbeddingRepositoryError):
            resolve_embedding_binding(db, saved_snapshot=snapshot.to_stage_state())


@pytest.mark.asyncio
async def test_a1_new_import_uses_binding_revision_not_mutable_provider_version(factory):
    with factory() as db:
        _job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        first = db.get(ModelProviderRevision, snapshot.provider_revision_id)
        provider = db.get(ModelProvider, first.provider_id)
        provider.api_base_url = "https://replacement.example/v1"
        db.flush()
        second = ModelProviderRevision(
            provider_id=provider.id, provider_version=provider.version,
            provider_type=provider.provider_type, api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext, api_key_mask=provider.api_key_mask,
            created_by=provider.updated_by,
        )
        db.add(second)
        db.commit()
    async with TestSessionLocal() as db:
        frozen = await freeze_embedding_binding_snapshot(db)
        assert frozen["provider_revision_id"] == str(snapshot.provider_revision_id)


@pytest.mark.asyncio
async def test_a1_http_activate_accepts_cas_contract_and_reports_stale_generation(factory):
    from app.api.dependencies import require_admin
    from app.database import get_async_session
    from app.main import app

    with factory() as db:
        current, incoming, generation = _seed_provider_and_bindings(db)
        current_id, incoming_id, version = current.id, incoming.id, incoming.config_version

    async def session_override():
        async with TestSessionLocal() as db:
            try:
                yield db
                await db.commit()
            except Exception:
                await db.rollback()
                raise

    old_overrides = dict(app.dependency_overrides)
    app.dependency_overrides[get_async_session] = session_override
    app.dependency_overrides[require_admin] = lambda: ADMIN
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.post(
                f"/api/v1/settings/model-bindings/{incoming_id}/activate",
                json={"version": version, "expected_generation": generation - 1,
                      "expected_active_binding_id": str(current_id), "idempotency_key": "review-stale-cas"},
            )
        assert response.status_code == 409, response.text
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(old_overrides)


def test_a2_reference_check_observes_committed_revocation_in_other_session(factory):
    with factory() as db:
        _job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        handle = acquire_reference(
            db, binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id,
            owner_type="import_job", owner_id=uuid.uuid4(), execution_token=uuid.uuid4(), expires_at=None,
        )
        db.commit()
    with factory() as reader:
        cached_reference = reader.get(ModelBindingReference, handle.id)
        assert cached_reference.released_at is None
        with factory() as writer:
            release_reference(writer, handle.id, handle.execution_token, "review-terminal")
            writer.commit()
        with pytest.raises(BusinessError):
            check_reference(reader, handle.id, handle.execution_token)


@pytest.mark.asyncio
async def test_a1_egress_retry_stops_after_revision_revocation(factory, monkeypatch):
    import httpx
    from app.clients.embedding import EmbeddingClient, EmbeddingError
    from app.services.settings.model_providers import ModelProviderHttpGateway

    with factory() as db:
        _job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        config = resolve_embedding_binding(db, saved_snapshot=snapshot.to_stage_state()).client_config
        db.rollback()
    calls = []

    class Resolver:
        async def resolve(self, hostname, port):
            return ("93.184.216.34",)

    def handler(request):
        calls.append(request)
        with factory() as db:
            db.get(ModelProviderRevision, snapshot.provider_revision_id).revoked_at = datetime.now(timezone.utc)
            db.commit()
        return httpx.Response(503, json={})

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    client = EmbeddingClient(config=config, gateway=ModelProviderHttpGateway(
        resolver=Resolver(), transport=httpx.MockTransport(handler),
    ))
    with pytest.raises(EmbeddingError):
        await client.embed(["test"])
    assert len(calls) == 1


def test_a1_activation_idempotency_is_durable_and_atomic(factory):
    from app.models import ModelPurposeOperation
    from app.schemas.model_hub import ModelBindingActivateRequest
    from app.services.settings.embedding_rebuilds import activate_embedding_request
    from sqlalchemy import func, select

    with factory() as db:
        current, incoming, generation = _seed_provider_and_bindings(db)
        body = ModelBindingActivateRequest(
            version=incoming.config_version, expected_generation=generation,
            expected_active_binding_id=current.id, idempotency_key="persisted-activation",
        )
        incoming_id = incoming.id
        result = activate_embedding_request(db, incoming_id, body=body, actor=ADMIN)
        assert db.in_transaction()
        db.commit()
    with factory() as db:
        replay = activate_embedding_request(db, incoming_id, body=body, actor=ADMIN)
        assert replay == result
        assert db.get(ModelPurposeControl, "question_embedding").generation == generation + 1
        assert db.scalar(select(func.count()).select_from(ModelPurposeOperation)) == 1
        changed = body.model_copy(update={"expected_generation": generation + 1})
        with pytest.raises(BusinessError):
            activate_embedding_request(db, incoming_id, body=changed, actor=ADMIN)


@pytest.mark.asyncio
async def test_a1_purpose_list_exposes_authoritative_cas_selection(factory):
    from app.services.settings.model_bindings import list_model_bindings

    with factory() as db:
        current, _incoming, generation = _seed_provider_and_bindings(db)
        current_id, revision_id = current.id, current.provider_revision_id
    async with TestSessionLocal() as db:
        payload = (await list_model_bindings(db))[0].model_dump(mode="json")
    assert payload.get("mode") == "managed"
    assert payload.get("generation") == generation
    assert payload["active"].get("provider_revision_id") == str(revision_id)
    assert payload["active"]["id"] == str(current_id)


@pytest.mark.parametrize("missing_evidence", [False, True])
def test_a1_activation_requires_matching_successful_test(factory, missing_evidence):
    from app.models import AuditEvent
    from app.services.settings.purpose_controls import activate_binding
    from sqlalchemy import delete

    with factory() as db:
        current, incoming, generation = _seed_provider_and_bindings(db)
        if missing_evidence:
            db.execute(delete(AuditEvent).where(AuditEvent.entity_id == incoming.id))
        else:
            incoming.parameters = {**incoming.parameters, "max_attempts": 1}
        db.commit()
        with pytest.raises(BusinessError) as rejected:
            activate_binding(
                db, incoming.id, expected_generation=generation,
                expected_active_binding_id=current.id, actor=ADMIN,
                idempotency_key="reject-untested-config",
            )
        assert rejected.value.code.value == "VERSION_CONFLICT"
        db.rollback()
        assert db.get(ModelPurposeControl, "question_embedding").generation == generation
