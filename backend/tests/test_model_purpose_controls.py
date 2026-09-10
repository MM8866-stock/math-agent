"""用途控制 CAS、指针一致性与显式配置来源。"""

from __future__ import annotations

import hashlib
import json
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)
_PARAMETERS = {
    "dimension": 1024,
    "encoding_format": "float",
    "batch_size": 16,
    "max_concurrency": 1,
    "timeout_seconds": 60,
    "max_attempts": 3,
    "max_input_tokens": 8192,
    "batch_token_budget": 32768,
    "vector_text_version": "question-v1",
    "api_path": "/embeddings",
}


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _request_hash(binding_id, expected_generation, expected_active_binding_id) -> str:
    payload = {
        "binding_id": str(binding_id),
        "expected_generation": expected_generation,
        "expected_active_binding_id": (
            None if expected_active_binding_id is None else str(expected_active_binding_id)
        ),
    }
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _seed_provider_and_bindings(session: Session, *, generation: int = 7):
    from app.models.model_purpose_control import ModelPurposeControl

    provider = ModelProvider(
        display_name=f"purpose-control-{uuid.uuid4().hex[:8]}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"test-ciphertext",
        api_key_mask="****test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=1,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    current = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=_PARAMETERS,
        embedding_version=f"question-v1:binding:{uuid.uuid4()}",
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    incoming = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=_PARAMETERS,
        embedding_version=f"question-v1:binding:{uuid.uuid4()}",
        config_version=2,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([current, incoming])
    session.flush()
    from tests.model_hub_support import record_binding_test

    record_binding_test(session, current)
    record_binding_test(session, incoming)
    control = session.get(ModelPurposeControl, "question_embedding")
    assert control is not None
    control.mode = "managed"
    control.generation = generation
    control.active_binding_id = current.id
    control.updated_by = USER_ID
    session.commit()
    return current, incoming, control.generation


def test_cas_aba_and_idempotent_replay(sync_session_factory, clean_business_tables):
    from app.models.model_purpose_control import ModelPurposeControl
    from app.services.settings.purpose_controls import activate_binding

    session = sync_session_factory()
    try:
        current, incoming, generation = _seed_provider_and_bindings(session, generation=7)
        first_key = "activate-aba-k1"
        first = activate_binding(
            session,
            incoming.id,
            expected_generation=generation,
            expected_active_binding_id=current.id,
            actor=ADMIN,
            idempotency_key=first_key,
        )
        session.commit()
        assert first["generation"] == 8
        refreshed = session.get(ModelPurposeControl, "question_embedding")
        assert refreshed.active_binding_id == incoming.id
        assert refreshed.generation == 8

        session.get(ModelBinding, current.id).status = ModelBindingStatus.ready
        session.commit()
        activate_binding(
            session,
            current.id,
            expected_generation=8,
            expected_active_binding_id=incoming.id,
            actor=ADMIN,
            idempotency_key="activate-aba-k2",
        )
        session.commit()
        rolled = session.get(ModelPurposeControl, "question_embedding")
        assert rolled.active_binding_id == current.id
        assert rolled.generation == 9

        with pytest.raises(BusinessError) as stale:
            activate_binding(
                session,
                incoming.id,
                expected_generation=7,
                expected_active_binding_id=current.id,
                actor=ADMIN,
                idempotency_key="activate-aba-k3",
            )
        session.rollback()
        assert stale.value.code is ErrorCode.VERSION_CONFLICT

        replay = activate_binding(
            session,
            incoming.id,
            expected_generation=7,
            expected_active_binding_id=current.id,
            actor=ADMIN,
            idempotency_key=first_key,
        )
        session.commit()
        assert replay == first
        final = session.get(ModelPurposeControl, "question_embedding")
        assert final.generation == 9
        assert final.active_binding_id == current.id
    finally:
        session.close()


def test_deferred_pointer_consistency(sync_session_factory, clean_business_tables):
    from app.models.model_purpose_control import ModelPurposeControl

    session = sync_session_factory()
    try:
        current, incoming, _generation = _seed_provider_and_bindings(session)
        current_id = current.id
        incoming_id = incoming.id
        wrong_purpose_binding_id = uuid.uuid4()
        wrong_purpose_binding = ModelBinding(
            id=wrong_purpose_binding_id,
            purpose="llm_analyzer",
            provider_id=current.provider_id,
            provider_revision_id=current.provider_revision_id,
            model_name="placeholder-analyzer",
            parameters=_PARAMETERS,
            embedding_version=f"none:llm_analyzer:{wrong_purpose_binding_id}",
            config_version=1,
            status=ModelBindingStatus.active,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(wrong_purpose_binding)
        analyzer = session.get(ModelPurposeControl, "llm_analyzer")
        analyzer.mode = "managed"
        analyzer.generation = 1
        analyzer.active_binding_id = wrong_purpose_binding.id
        session.commit()
        wrong_id = wrong_purpose_binding.id
    finally:
        session.close()

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with engine.begin() as connection:
            connection.execute(
                text("SET CONSTRAINTS ALL DEFERRED")
            )
            connection.execute(
                text(
                    "UPDATE model_bindings SET status = 'retired' WHERE id = :id"
                ),
                {"id": current_id},
            )
            connection.execute(
                text(
                    "UPDATE model_bindings SET status = 'active' WHERE id = :id"
                ),
                {"id": incoming_id},
            )
            connection.execute(
                text(
                    "UPDATE model_purpose_controls "
                    "SET active_binding_id = :binding, generation = generation + 1 "
                    "WHERE purpose = 'question_embedding'"
                ),
                {"binding": incoming_id},
            )

        with pytest.raises(Exception):
            with engine.begin() as connection:
                connection.execute(text("SET CONSTRAINTS ALL DEFERRED"))
                connection.execute(
                    text(
                        "UPDATE model_purpose_controls "
                        "SET active_binding_id = :binding "
                        "WHERE purpose = 'question_embedding'"
                    ),
                    {"binding": wrong_id},
                )
        with engine.connect() as connection:
            pointer = connection.execute(
                text(
                    "SELECT active_binding_id FROM model_purpose_controls "
                    "WHERE purpose = 'question_embedding'"
                )
            ).scalar()
            assert pointer == incoming_id
    finally:
        engine.dispose()


def test_disabled_mode_does_not_fall_back_to_env(sync_session_factory, clean_business_tables, monkeypatch):
    from app.models.model_purpose_control import ModelPurposeControl
    from app.services.settings.purpose_controls import check_admission, resolve_purpose

    monkeypatch.setenv("LLM_API_KEY", "sk-should-not-be-used")
    session = sync_session_factory()
    try:
        current, _incoming, _generation = _seed_provider_and_bindings(session)
        control = session.get(ModelPurposeControl, "question_embedding")
        control.mode = "disabled"
        session.commit()
        with pytest.raises(BusinessError) as exc:
            selection = resolve_purpose(session, "question_embedding")
            check_admission(session, selection)
        assert exc.value.code is ErrorCode.CONFIG_DISABLED
        assert current.id is not None
    finally:
        session.close()


def test_managed_missing_active_does_not_use_env(sync_session_factory, clean_business_tables, monkeypatch):
    from app.models.model_purpose_control import ModelPurposeControl
    from app.services.settings.purpose_controls import resolve_purpose

    monkeypatch.setenv("LLM_API_URL", "https://example.invalid/v1")
    session = sync_session_factory()
    try:
        control = session.get(ModelPurposeControl, "llm_analyzer")
        control.mode = "managed"
        control.active_binding_id = None
        control.generation = 1
        with pytest.raises(Exception):
            session.commit()
        session.rollback()
        control = session.get(ModelPurposeControl, "llm_analyzer")
        control.mode = "managed"
        control.active_binding_id = None
        with pytest.raises(BusinessError) as exc:
            resolve_purpose(session, "llm_analyzer")
        assert exc.value.code in {
            ErrorCode.CONFIG_UNAVAILABLE,
            ErrorCode.MODEL_NOT_CONFIGURED,
            ErrorCode.VERSION_CONFLICT,
        }
    finally:
        session.close()
