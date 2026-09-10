from __future__ import annotations

from datetime import datetime, timedelta, timezone
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models import (
    EmbeddingRebuildStatus,
    EmbeddingRebuildJob,
    ModelBinding,
    ModelBindingStatus,
    ModelHubOutbox,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Question,
    QuestionQuality,
    QuestionType,
)
from app.services.settings.embedding_rebuilds import (
    create_embedding_rebuild,
    retry_embedding_rebuild,
)
from app.services.settings.rebuild_outbox import drain_rebuild_outbox
from tests.conftest import TEST_DB_SYNC_URL, USER_ID
from tests.model_hub_support import record_binding_test


ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)
pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _parameters() -> dict[str, object]:
    return {
        "dimension": 1024,
        "encoding_format": "float",
        "batch_size": 1,
        "max_concurrency": 1,
        "timeout_seconds": 30,
        "max_attempts": 3,
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
        "vector_text_version": "question-v1",
        "api_path": "/embeddings",
    }


def _queued_rebuild(session):
    purpose = f"question_embedding_outbox_{uuid.uuid4().hex[:8]}"
    provider = ModelProvider(
        display_name=f"outbox-provider-{uuid.uuid4()}",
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
    old = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=_parameters(),
        embedding_version=f"old:{uuid.uuid4()}",
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=_parameters(),
        embedding_version=f"new:{uuid.uuid4()}",
        config_version=2,
        status=ModelBindingStatus.ready,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([old, new])
    session.flush()
    record_binding_test(session, new)
    session.add(
        ModelPurposeControl(
            purpose=purpose,
            mode="managed",
            generation=1,
            active_binding_id=old.id,
        )
    )
    session.add(
        Question(
            question_type=QuestionType.subjective,
            stem_text="outbox rebuild question",
            content_fingerprint="a" * 64,
            quality_status=QuestionQuality.active,
        )
    )
    session.flush()
    return create_embedding_rebuild(
        session,
        new.id,
        expected_version=new.config_version,
        actor=ADMIN,
        commit=False,
    )


def test_rebuild_outbox_is_written_with_rebuild_transaction(sync_session_factory):
    with sync_session_factory() as session:
        rebuild = _queued_rebuild(session)
        assert session.get(EmbeddingRebuildJob, rebuild.id) is not None
        outbox = session.scalar(
            select(ModelHubOutbox).where(ModelHubOutbox.rebuild_id == rebuild.id)
        )
        assert outbox is not None
        assert outbox.state == "pending"
        assert outbox.payload == {"rebuild_id": str(rebuild.id)}

        session.rollback()

    with sync_session_factory() as check:
        assert check.scalar(select(EmbeddingRebuildJob.id)) is None
        assert check.scalar(select(ModelHubOutbox.id)) is None


def test_outbox_redelivery_after_send_crash(sync_session_factory):
    started_at = datetime(2026, 9, 10, tzinfo=timezone.utc)
    with sync_session_factory() as session:
        rebuild = _queued_rebuild(session)
        session.commit()
        delivered: list[str] = []

        def crash_after_send(rebuild_id: str) -> None:
            delivered.append(rebuild_id)
            raise RuntimeError("worker crashed after Celery accepted the message")

        assert (
            drain_rebuild_outbox(
                session,
                dispatcher=crash_after_send,
                now=started_at,
            )
            == 0
        )
        row = session.scalar(
            select(ModelHubOutbox).where(ModelHubOutbox.rebuild_id == rebuild.id)
        )
        assert row is not None
        assert row.state == "claimed"
        assert row.attempt_count == 1

        assert (
            drain_rebuild_outbox(
                session,
                dispatcher=lambda rebuild_id: delivered.append(rebuild_id),
                now=started_at + timedelta(seconds=30),
            )
            == 0
        )
        assert (
            drain_rebuild_outbox(
                session,
                dispatcher=lambda rebuild_id: delivered.append(rebuild_id),
                now=started_at + timedelta(seconds=61),
            )
            == 1
        )
        session.expire_all()
        row = session.scalar(
            select(ModelHubOutbox).where(ModelHubOutbox.rebuild_id == rebuild.id)
        )
        assert row is not None
        assert row.state == "sent"
        assert row.sent_at == started_at + timedelta(seconds=61)
        assert row.attempt_count == 2
        assert delivered == [str(rebuild.id), str(rebuild.id)]


def test_outbox_dispatch_does_not_hold_a_database_transaction(sync_session_factory):
    with sync_session_factory() as session:
        rebuild = _queued_rebuild(session)
        session.commit()
        delivered = []

        def dispatch(rebuild_id):
            assert not session.in_transaction()
            with sync_session_factory() as probe:
                row = probe.scalar(select(ModelHubOutbox).where(
                    ModelHubOutbox.rebuild_id == rebuild.id,
                ).with_for_update(nowait=True))
                assert row.state == "claimed"
                delivered.append(rebuild_id)

        assert drain_rebuild_outbox(session, dispatcher=dispatch) == 1
        assert delivered == [str(rebuild.id)]


def test_reconcile_respects_an_unexpired_outbox_claim(
    sync_session_factory,
    monkeypatch,
):
    """Recovery must not bypass the lease after a dispatcher-side crash."""
    with sync_session_factory() as session:
        _queued_rebuild(session)
        session.commit()
        now = datetime.now(timezone.utc)

        def crash_after_send(_rebuild_id: str) -> None:
            raise RuntimeError("crash after accepting the outbox claim")

        assert (
            drain_rebuild_outbox(
                session,
                dispatcher=crash_after_send,
                now=now,
            )
            == 0
        )

    from app.tasks import embedding_rebuild_tasks as task_module

    dispatched: list[str] = []

    class FakeDispatchTask:
        @staticmethod
        def delay(rebuild_id: str) -> None:
            dispatched.append(rebuild_id)

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(task_module, "dispatch_embedding_rebuild", FakeDispatchTask)

    result = task_module.reconcile_embedding_rebuilds.run(limit=1)

    assert result == {"dispatched_count": 0}
    assert dispatched == []


def test_reconcile_rearms_a_stale_sent_nonterminal_rebuild(
    sync_session_factory,
    monkeypatch,
):
    started_at = datetime(2026, 9, 10, tzinfo=timezone.utc)
    with sync_session_factory() as session:
        rebuild = _queued_rebuild(session)
        rebuild_id = rebuild.id
        session.commit()
        assert (
            drain_rebuild_outbox(
                session,
                dispatcher=lambda _rebuild_id: None,
                now=started_at,
            )
            == 1
        )

    from app.tasks import embedding_rebuild_tasks as task_module

    dispatched: list[str] = []

    class FakeDispatchTask:
        @staticmethod
        def delay(rebuild_id: str) -> None:
            dispatched.append(rebuild_id)

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(task_module, "dispatch_embedding_rebuild", FakeDispatchTask)
    monkeypatch.setattr(
        task_module,
        "utcnow",
        lambda: started_at + timedelta(seconds=61),
    )

    result = task_module.reconcile_embedding_rebuilds.run(limit=1)

    assert result == {"dispatched_count": 1}
    assert dispatched == [str(rebuild_id)]
    with sync_session_factory() as session:
        row = session.scalar(
            select(ModelHubOutbox).where(ModelHubOutbox.rebuild_id == rebuild_id)
        )
        assert row is not None
        assert row.state == "sent"
        assert row.attempt_count == 2
        assert row.sent_at == started_at + timedelta(seconds=61)


def test_retry_rearms_a_sent_outbox_event(sync_session_factory):
    with sync_session_factory() as session:
        rebuild = _queued_rebuild(session)
        session.commit()
        rebuild_id = rebuild.id

        assert drain_rebuild_outbox(session, dispatcher=lambda _rebuild_id: None) == 1
        rebuild = session.get(EmbeddingRebuildJob, rebuild_id)
        new_binding = session.get(ModelBinding, rebuild.new_binding_id)
        assert rebuild is not None
        assert new_binding is not None
        rebuild.status = EmbeddingRebuildStatus.failed
        new_binding.status = ModelBindingStatus.failed
        session.commit()

        retry_embedding_rebuild(session, rebuild_id, actor=ADMIN)
        row = session.scalar(
            select(ModelHubOutbox).where(ModelHubOutbox.rebuild_id == rebuild_id)
        )
        assert row is not None
        assert row.state == "pending"
        assert row.sent_at is None

        delivered: list[str] = []
        assert (
            drain_rebuild_outbox(
                session,
                dispatcher=lambda value: delivered.append(value),
            )
            == 1
        )
        assert delivered == [str(rebuild_id)]
