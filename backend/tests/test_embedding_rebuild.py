import uuid

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models import (
    EmbeddingRebuildStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    Question,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.settings.embedding_rebuilds import (
    cancel_embedding_rebuild,
    create_embedding_rebuild,
    run_embedding_rebuild,
)
from tests.conftest import TEST_DB_SYNC_URL, USER_ID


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


def _bindings(session):
    marker = uuid.uuid4().hex[:8]
    purpose = f"question_embedding_{marker}"
    provider = ModelProvider(
        display_name=f"重建测试-{uuid.uuid4().hex[:8]}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="****1234",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "batch_size": 16,
        "max_concurrency": 4,
        "timeout_seconds": 30,
        "max_attempts": 3,
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
    }
    old = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": f"question-v1-{marker}"},
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": f"question-v2-{marker}"},
        config_version=2,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([old, new])
    session.flush()
    return old, new


def _questions(session, count=2):
    questions = [
        Question(
            question_type=QuestionType.subjective,
            stem_text=f"向量重建题 {index}",
            content_fingerprint=str(index).ljust(64, "0"),
            quality_status=QuestionQuality.active,
        )
        for index in range(1, count + 1)
    ]
    session.add_all(questions)
    session.flush()
    return questions


def test_activation_without_questions_switches_immediately(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)

        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        assert rebuild is None
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active


def test_failed_rebuild_keeps_old_binding_active(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        questions = _questions(session)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        def fail_one(question):
            if question.id == questions[1].id:
                raise RuntimeError("provider failed")
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=fail_one)

        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.failed
        assert rebuild.status is EmbeddingRebuildStatus.failed
        assert rebuild.failed_count == 1


def test_successful_rebuild_switches_all_vectors_atomically(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        questions = _questions(session, count=3)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda question: [1.0] + [0.0] * 1023,
        )

        vector_count = session.scalar(
            select(func.count(QuestionEmbedding.id)).where(
                QuestionEmbedding.question_id.in_([question.id for question in questions]),
                QuestionEmbedding.embedding_version
                == new.parameters["vector_text_version"],
            )
        )
        assert vector_count == 3
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == rebuild.total_count


def test_cancelled_rebuild_removes_only_unactivated_new_vectors(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        old_vector = QuestionEmbedding(
            question_id=question.id,
            embedding_model=old.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=old.parameters["vector_text_version"],
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
        new_vector = QuestionEmbedding(
            question_id=question.id,
            embedding_model=new.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=new.parameters["vector_text_version"],
            content_hash=question.content_fingerprint,
            embedding=[0.0, 1.0] + [0.0] * 1022,
        )
        session.add_all([old_vector, new_vector])
        session.flush()
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        cancel_embedding_rebuild(session, rebuild.id, actor=ADMIN)
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda question: [0.0, 1.0] + [0.0] * 1022,
        )

        versions = set(
            session.scalars(
                select(QuestionEmbedding.embedding_version).where(
                    QuestionEmbedding.question_id == question.id
                )
            ).all()
        )
        assert versions == {old.parameters["vector_text_version"]}
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.ready
        assert rebuild.status is EmbeddingRebuildStatus.cancelled


@pytest.mark.asyncio
async def test_admin_activate_binding_creates_rebuild_and_dispatches(
    client,
    db_session,
    monkeypatch,
):
    marker = uuid.uuid4().hex[:8]
    provider = ModelProvider(
        display_name=f"API 重建-{marker}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="****1234",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "vector_text_version": f"api-old-{marker}",
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
    }
    old = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=parameters,
        config_version=101,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": f"api-new-{marker}"},
        config_version=102,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    question = Question(
        question_type=QuestionType.subjective,
        stem_text=f"API 重建题-{marker}",
        content_fingerprint=marker.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    db_session.add_all([old, new, question])
    await db_session.commit()
    calls = []
    monkeypatch.setattr(
        "app.api.settings.dispatch_embedding_rebuild.delay",
        lambda rebuild_id: calls.append(rebuild_id),
    )

    activated = await client.post(
        f"/api/v1/settings/model-bindings/{new.id}/activate",
        json={"version": new.config_version},
    )
    rebuild_id = activated.json()["rebuild"]["id"]
    status = await client.get(
        f"/api/v1/settings/embedding-rebuilds/{rebuild_id}"
    )
    cancelled = await client.post(
        f"/api/v1/settings/embedding-rebuilds/{rebuild_id}/cancel"
    )

    assert activated.status_code == 202
    assert activated.json()["activated"] is False
    assert status.status_code == 200
    assert status.json()["status"] == "queued"
    assert cancelled.status_code == 200
    assert cancelled.json()["cancel_requested"] is True
    assert calls == [rebuild_id, rebuild_id]
