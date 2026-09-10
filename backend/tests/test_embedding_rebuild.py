from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid
from threading import Event, Thread

import pytest
from sqlalchemy import create_engine, delete, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models import (
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Paper,
    Question,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.settings.embedding_rebuilds import (
    MAX_FINAL_CATCH_UP_ROUNDS,
    _upsert_question_embedding,
    cancel_embedding_rebuild,
    cleanup_binding_vectors,
    create_embedding_rebuild,
    recoverable_embedding_rebuild_ids,
    retry_embedding_rebuild,
    run_embedding_rebuild,
)
from app.utils.errors import BusinessError, ErrorCode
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
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(revision)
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
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": "question-v1"},
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": "question-v1"},
        config_version=2,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([old, new])
    session.flush()
    from tests.model_hub_support import record_binding_test

    record_binding_test(session, new)
    session.add(ModelPurposeControl(
        purpose=purpose, mode="managed", generation=1, active_binding_id=old.id,
    ))
    session.flush()
    assert old.embedding_version != new.embedding_version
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
                QuestionEmbedding.question_id.in_(
                    [question.id for question in questions]
                ),
                QuestionEmbedding.embedding_version == new.embedding_version,
            )
        )
        assert vector_count == 3
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == rebuild.total_count


def test_worker_refreshes_total_for_questions_added_after_creation(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        first_question = _questions(session, count=1)[0]
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild_id = rebuild.id
        new_version = new.embedding_version

    with sync_session_factory() as insert_session:
        second_question = _questions(insert_session, count=1)[0]
        second_question_id = second_question.id
        insert_session.commit()

    with sync_session_factory() as session:
        completed = run_embedding_rebuild(
            session,
            rebuild_id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )

        assert completed.status is EmbeddingRebuildStatus.completed
        assert completed.total_count == 2
        assert completed.processed_count == 2
        assert float(completed.progress) == 1
        assert set(
            session.scalars(
                select(QuestionEmbedding.question_id).where(
                    QuestionEmbedding.embedding_version == new_version
                )
            )
        ) == {first_question.id, second_question_id}


def test_latest_failed_rebuild_can_be_retried(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda _question: (_ for _ in ()).throw(RuntimeError("failed")),
        )

        retried = retry_embedding_rebuild(session, rebuild.id, actor=ADMIN)

        assert retried.status is EmbeddingRebuildStatus.queued
        assert retried.retry_count == 1
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.rebuilding


@pytest.mark.parametrize("complete_takeover", [False, True])
def test_superseded_failed_rebuild_cannot_be_retried(
    sync_session_factory,
    complete_takeover,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        first = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            first.id,
            embed=lambda _question: (_ for _ in ()).throw(RuntimeError("failed")),
        )
        new.status = ModelBindingStatus.ready
        session.commit()
        takeover = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        if complete_takeover:
            run_embedding_rebuild(
                session,
                takeover.id,
                embed=lambda _question: [1.0] + [0.0] * 1023,
            )

        with pytest.raises(BusinessError) as caught:
            retry_embedding_rebuild(session, first.id, actor=ADMIN)

        assert caught.value.code is ErrorCode.TASK_NOT_RETRYABLE
        assert first.status is EmbeddingRebuildStatus.failed
        if complete_takeover:
            assert takeover.status is EmbeddingRebuildStatus.completed
            assert old.status is ModelBindingStatus.retired
            assert new.status is ModelBindingStatus.active
        else:
            assert takeover.status is EmbeddingRebuildStatus.queued
            assert old.status is ModelBindingStatus.active
            assert new.status is ModelBindingStatus.rebuilding


def test_cancelled_rebuild_removes_only_unactivated_new_vectors(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        old_vector = QuestionEmbedding(
            question_id=question.id,
            embedding_model=old.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=old.embedding_version,
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
        new_vector = QuestionEmbedding(
            question_id=question.id,
            embedding_model=new.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=new.embedding_version,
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
        assert versions == {old.embedding_version}
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.ready
        assert rebuild.status is EmbeddingRebuildStatus.cancelled


def test_retired_cleanup_never_deletes_active_binding_vectors(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        session.add(
            QuestionEmbedding(
                question_id=question.id,
                embedding_model=old.model_name,
                embedding_dimension=1024,
                output_dtype="float",
                embedding_version=old.embedding_version,
                content_hash=question.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
            )
        )
        session.flush()
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda question: [0.0, 1.0] + [0.0] * 1022,
        )
        old.retired_at = datetime.now(timezone.utc) - timedelta(days=8)
        session.commit()

        deleted = cleanup_binding_vectors(session, old.id, actor=ADMIN)
        versions = set(
            session.scalars(
                select(QuestionEmbedding.embedding_version).where(
                    QuestionEmbedding.question_id == question.id
                )
            ).all()
        )

        assert deleted == 1
        assert versions == {new.embedding_version}


@pytest.mark.parametrize(
    "import_status",
    [
        ImportJobStatus.queued,
        ImportJobStatus.running,
        ImportJobStatus.failed,
    ],
)
def test_retired_cleanup_rejects_recoverable_frozen_import_reference(
    sync_session_factory,
    import_status,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        paper = Paper(
            paper_title="冻结向量引用",
            source_provider="local_upload",
        )
        session.add_all([batch, paper])
        session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=import_status,
            stage_inputs={
                "embedding_binding_snapshot": {
                    "binding_id": str(old.id),
                    "provider_revision_id": str(old.provider_revision_id),
                }
            },
        )
        session.add(job)
        session.flush()
        from app.services.settings.binding_references import acquire_reference

        acquire_reference(
            session,
            binding_id=old.id,
            provider_revision_id=old.provider_revision_id,
            owner_type="import_job",
            owner_id=job.id,
            execution_token=uuid.uuid4(),
            expires_at=None,
        )
        old.retired_at = datetime.now(timezone.utc) - timedelta(days=8)
        session.commit()

        with pytest.raises(BusinessError) as raised:
            cleanup_binding_vectors(session, old.id, actor=ADMIN)

        assert raised.value.code is ErrorCode.RESOURCE_IN_USE


def test_completed_rebuild_is_idempotent_under_duplicate_delivery(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed(_question):
            nonlocal calls
            calls += 1
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)
        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert calls == 1
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert new.status is ModelBindingStatus.active
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.question_id == question.id,
                    QuestionEmbedding.embedding_version == new.embedding_version,
                )
            )
            == 1
        )


def test_redelivered_running_rebuild_skips_already_embedded_questions(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        questions = _questions(session, count=3)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        embed_calls = []

        def embed(question):
            embed_calls.append(question.id)
            return [1.0] + [0.0] * 1023

        # 模拟 worker 中断后的重投递：前两题的向量已写入，任务停留在 running。
        _upsert_question_embedding(session, questions[0], new, [1.0] + [0.0] * 1023)
        _upsert_question_embedding(session, questions[1], new, [1.0] + [0.0] * 1023)
        rebuild.status = EmbeddingRebuildStatus.running
        new.status = ModelBindingStatus.rebuilding
        session.commit()

        completed = run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert embed_calls == [questions[2].id]
        assert completed.status is EmbeddingRebuildStatus.completed
        assert completed.processed_count == completed.total_count == 3
        assert new.status is ModelBindingStatus.active


def test_duplicate_delivery_refreshes_preloaded_completed_state(sync_session_factory):
    with sync_session_factory() as stale_session:
        _old, new = _bindings(stale_session)
        _questions(stale_session, count=1)
        rebuild = create_embedding_rebuild(
            stale_session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild_id = rebuild.id
        assert rebuild.status is EmbeddingRebuildStatus.queued

        with sync_session_factory() as worker_session:
            run_embedding_rebuild(
                worker_session,
                rebuild_id,
                embed=lambda _question: [1.0] + [0.0] * 1023,
            )

        duplicate_calls = 0

        def duplicate_embed(_question):
            nonlocal duplicate_calls
            duplicate_calls += 1
            return [1.0] + [0.0] * 1023

        current = run_embedding_rebuild(
            stale_session,
            rebuild_id,
            embed=duplicate_embed,
        )

        assert duplicate_calls == 0
        assert current.status is EmbeddingRebuildStatus.completed
        assert new.status is ModelBindingStatus.active


def test_cancelled_duplicate_cannot_downgrade_completed_takeover(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        first = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        cancel_embedding_rebuild(session, first.id, actor=ADMIN)
        run_embedding_rebuild(
            session,
            first.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )
        second = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            second.id,
            embed=lambda _question: [0.0, 1.0] + [0.0] * 1022,
        )

        duplicate_calls = 0

        def duplicate_embed(_question):
            nonlocal duplicate_calls
            duplicate_calls += 1
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, first.id, embed=duplicate_embed)

        assert duplicate_calls == 0
        assert first.status is EmbeddingRebuildStatus.cancelled
        assert second.status is EmbeddingRebuildStatus.completed
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.question_id == question.id,
                    QuestionEmbedding.embedding_version == new.embedding_version,
                )
            )
            == 1
        )


def test_old_cancel_cannot_reset_binding_owned_by_new_rebuild(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        first = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        def fail_embedding(_question):
            raise RuntimeError("failed")

        run_embedding_rebuild(
            session,
            first.id,
            embed=fail_embedding,
        )
        new.status = ModelBindingStatus.ready
        session.commit()
        second = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        first.cancel_requested = True
        session.commit()

        run_embedding_rebuild(
            session,
            first.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )

        assert first.status is EmbeddingRebuildStatus.cancelled
        assert second.status is EmbeddingRebuildStatus.queued
        assert new.status is ModelBindingStatus.rebuilding


def test_old_worker_failure_cannot_mark_new_owner_binding_failed(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        first = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        first.status = EmbeddingRebuildStatus.failed
        new.status = ModelBindingStatus.ready
        session.commit()
        second = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        first.status = EmbeddingRebuildStatus.queued
        session.commit()

        run_embedding_rebuild(
            session,
            first.id,
            embed=lambda _question: (_ for _ in ()).throw(RuntimeError("failed")),
        )

        assert first.status is EmbeddingRebuildStatus.failed
        assert second.status is EmbeddingRebuildStatus.queued
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.rebuilding


def test_superseded_worker_cannot_downgrade_active_binding(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        first = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            first.id,
            embed=lambda _question: (_ for _ in ()).throw(RuntimeError("failed")),
        )
        new.status = ModelBindingStatus.ready
        session.commit()
        second = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            second.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )
        first.status = EmbeddingRebuildStatus.queued
        session.commit()

        run_embedding_rebuild(
            session,
            first.id,
            embed=lambda _question: (_ for _ in ()).throw(
                AssertionError("superseded worker must not embed")
            ),
        )

        assert first.status is EmbeddingRebuildStatus.failed
        assert first.current_error == "embedding rebuild was superseded"
        assert second.status is EmbeddingRebuildStatus.completed
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active


def test_failed_catch_up_rolls_back_callback_side_effects(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed(question):
            nonlocal calls
            calls += 1
            if calls == 1:
                _questions(session, count=1)
                return [1.0] + [0.0] * 1023
            new.parameters = {**new.parameters, "uncommitted_callback_value": True}
            session.flush()
            raise RuntimeError(f"failed for {question.id}")

        run_embedding_rebuild(session, rebuild.id, embed=embed)
        session.expire_all()

        saved_binding = session.get(ModelBinding, new.id)
        assert calls == 2
        assert rebuild.status is EmbeddingRebuildStatus.failed
        assert "uncommitted_callback_value" not in saved_binding.parameters


def test_switch_catches_question_created_after_initial_snapshot(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        late_question = None

        def embed(_question):
            nonlocal late_question
            if late_question is None:
                late_question = _questions(session, count=1)[0]
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert late_question is not None
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.total_count == 2
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.embedding_version == new.embedding_version
                )
            )
            == 2
        )


def test_final_catch_up_is_bounded_under_continuous_writes(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed(_question):
            nonlocal calls
            calls += 1
            with sync_session_factory() as writer:
                _questions(writer, count=1)
                writer.commit()
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert calls == 1 + MAX_FINAL_CATCH_UP_ROUNDS
        assert rebuild.status is EmbeddingRebuildStatus.failed
        assert rebuild.current_error == (
            "embedding rebuild could not reach a stable question set"
        )
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.failed


def test_question_deleted_during_initial_embedding_is_not_a_failure(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        def embed(question):
            with sync_session_factory() as writer:
                writer.execute(delete(Question).where(Question.id == question.id))
                writer.commit()
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.total_count == 0
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active


def test_question_deleted_during_final_catch_up_is_not_a_failure(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed(question):
            nonlocal calls
            calls += 1
            with sync_session_factory() as writer:
                if calls == 1:
                    _questions(writer, count=1)
                else:
                    writer.execute(delete(Question).where(Question.id == question.id))
                writer.commit()
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert calls == 2
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.total_count == 1
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active


def test_rebuild_batches_with_binding_size_and_concurrency(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        new.parameters = {
            **new.parameters,
            "batch_size": 2,
            "max_concurrency": 2,
        }
        from tests.model_hub_support import record_binding_test

        record_binding_test(session, new)
        _questions(session, count=5)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        windows = []

        def embed_many(questions, *, cancel_requested, heartbeat):
            windows.append(len(questions))
            assert cancel_requested() is False
            assert heartbeat() is True
            return [[1.0] + [0.0] * 1023 for _question in questions]

        run_embedding_rebuild(session, rebuild.id, embed_many=embed_many)

        assert windows == [4, 1]
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == 5


def test_cancel_during_final_catch_up_wins_over_failed_status(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed_many(questions, *, cancel_requested, heartbeat):
            nonlocal calls
            calls += 1
            if calls == 1:
                _questions(session, count=1)
                return [[1.0] + [0.0] * 1023 for _question in questions]
            with sync_session_factory() as cancel_session:
                cancel_rebuild = cancel_session.get(
                    EmbeddingRebuildJob,
                    rebuild.id,
                    with_for_update=True,
                )
                cancel_rebuild.cancel_requested = True
                cancel_session.commit()
            raise RuntimeError("cancelled during final catch-up")

        run_embedding_rebuild(session, rebuild.id, embed_many=embed_many)

        assert calls == 2
        assert rebuild.status is EmbeddingRebuildStatus.cancelled
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.ready
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.embedding_version == new.embedding_version
                )
            )
            == 0
        )


def test_concurrent_cancel_commits_during_unlocked_final_catch_up(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild_id = rebuild.id
        old_id = old.id
        new_id = new.id
        new_version = new.embedding_version

    catch_up_started = Event()
    release_catch_up = Event()
    cancel_finished = Event()
    errors = []
    calls = 0

    def embed(_question):
        nonlocal calls
        calls += 1
        if calls == 1:
            with sync_session_factory() as insert_session:
                _questions(insert_session, count=1)
                insert_session.commit()
        else:
            catch_up_started.set()
            if not release_catch_up.wait(timeout=5):
                raise TimeoutError("final catch-up was not released")
        return [1.0] + [0.0] * 1023

    def rebuild_worker():
        try:
            with sync_session_factory() as worker_session:
                run_embedding_rebuild(worker_session, rebuild_id, embed=embed)
        except Exception as exc:  # pragma: no cover - asserted through errors
            errors.append(exc)

    def cancel_worker():
        try:
            with sync_session_factory() as cancel_session:
                cancel_embedding_rebuild(cancel_session, rebuild_id, actor=ADMIN)
            cancel_finished.set()
        except Exception as exc:  # pragma: no cover - asserted through errors
            errors.append(exc)

    worker = Thread(target=rebuild_worker)
    worker.start()
    assert catch_up_started.wait(timeout=5)
    canceller = Thread(target=cancel_worker)
    canceller.start()
    try:
        assert cancel_finished.wait(timeout=2)
    finally:
        release_catch_up.set()
        worker.join(timeout=5)
        canceller.join(timeout=5)

    assert not worker.is_alive()
    assert not canceller.is_alive()
    assert errors == []
    assert calls == 2
    with sync_session_factory() as session:
        rebuild = session.get(EmbeddingRebuildJob, rebuild_id)
        old = session.get(ModelBinding, old_id)
        new = session.get(ModelBinding, new_id)
        assert rebuild.status is EmbeddingRebuildStatus.cancelled
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.ready
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.embedding_version == new_version
                )
            )
            == 0
        )


def test_duplicate_worker_cannot_cross_commit_advisory_lock(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild_id = rebuild.id

    started = Event()
    release = Event()
    errors = []

    def first_worker():
        try:
            with sync_session_factory() as session:
                run_embedding_rebuild(
                    session,
                    rebuild_id,
                    embed=lambda _question: _blocking_vector(started, release),
                )
        except Exception as exc:  # pragma: no cover - asserted through errors
            errors.append(exc)

    worker = Thread(target=first_worker)
    worker.start()
    assert started.wait(timeout=5)
    try:
        with sync_session_factory() as session:
            lock_states = set(
                session.scalars(
                    text(
                        "SELECT activity.state "
                        "FROM pg_locks AS locks "
                        "JOIN pg_stat_activity AS activity "
                        "ON activity.pid = locks.pid "
                        "WHERE locks.locktype = 'advisory' "
                        "AND locks.granted "
                        "AND activity.datname = current_database()"
                    )
                ).all()
            )
            assert "idle" in lock_states
            assert "idle in transaction" not in lock_states
            duplicate_calls = 0

            def duplicate_embed(_question):
                nonlocal duplicate_calls
                duplicate_calls += 1
                return [1.0] + [0.0] * 1023

            current = run_embedding_rebuild(
                session,
                rebuild_id,
                embed=duplicate_embed,
            )

            assert current.status is EmbeddingRebuildStatus.running
            assert duplicate_calls == 0
    finally:
        release.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert errors == []
    with sync_session_factory() as session:
        completed = session.get(EmbeddingRebuildJob, rebuild_id)
        assert completed.status is EmbeddingRebuildStatus.completed
        remaining_locks = session.scalar(
            text(
                "SELECT count(*) "
                "FROM pg_locks AS locks "
                "JOIN pg_stat_activity AS activity ON activity.pid = locks.pid "
                "WHERE locks.locktype = 'advisory' "
                "AND locks.granted "
                "AND activity.datname = current_database()"
            )
        )
        assert remaining_locks == 0


def test_rebuild_purpose_lock_timeout_preserves_the_active_binding(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        _upsert_question_embedding(session, question, new, [1.0] + [0.0] * 1023)
        session.commit()
        purpose = new.purpose
        rebuild_id = rebuild.id
        old_id = old.id
        new_id = new.id

    from app.services.settings import embedding_rebuilds as rebuild_module

    with sync_session_factory() as locker:
        locked_control = locker.scalar(
            select(ModelPurposeControl)
            .where(ModelPurposeControl.purpose == purpose)
            .with_for_update()
        )
        assert locked_control is not None
        with sync_session_factory() as switch_session:
            assert rebuild_module._try_atomic_switch(switch_session, rebuild_id) is None
            switch_session.rollback()

    with sync_session_factory() as session:
        rebuild = session.get(EmbeddingRebuildJob, rebuild_id)
        old = session.get(ModelBinding, old_id)
        new = session.get(ModelBinding, new_id)
        control = session.get(ModelPurposeControl, purpose)
        assert rebuild is not None
        assert old is not None
        assert new is not None
        assert control is not None
        assert rebuild.status is EmbeddingRebuildStatus.queued
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.rebuilding
        assert control.active_binding_id == old.id


def test_unlock_failure_invalidates_advisory_lock_connection(monkeypatch):
    from app.services.settings import embedding_rebuilds as rebuild_module

    class FakeLockConnection:
        def __init__(self):
            self.invalidated = False
            self.closed = False
            self.transaction = False

        def scalar(self, statement):
            if "pg_try_advisory_lock" in str(statement):
                self.transaction = True
                return True
            raise RuntimeError("unlock failed")

        def commit(self):
            self.transaction = False

        def rollback(self):
            self.transaction = False

        def invalidate(self):
            self.invalidated = True

        def in_transaction(self):
            return self.transaction

        def close(self):
            self.closed = True

    lock_connection = FakeLockConnection()

    class FakeBind:
        def connect(self):
            return lock_connection

    class FakeSession:
        def get_bind(self):
            return FakeBind()

        def rollback(self):
            pass

        def expire_all(self):
            pass

    monkeypatch.setattr(
        rebuild_module,
        "_run_embedding_rebuild",
        lambda *_args, **_kwargs: "completed",
    )

    result = rebuild_module.run_embedding_rebuild(
        FakeSession(),
        uuid.uuid4(),
        embed=lambda _question: [],
    )

    assert result == "completed"
    assert lock_connection.invalidated
    assert lock_connection.closed


def test_nonterminal_rebuilds_are_discoverable_for_recovery(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        assert recoverable_embedding_rebuild_ids(session) == [rebuild.id]
        rebuild.status = EmbeddingRebuildStatus.running
        rebuild.processed_count = 1
        rebuild.progress = 1
        session.commit()
        assert recoverable_embedding_rebuild_ids(session) == [rebuild.id]

        rebuild.status = EmbeddingRebuildStatus.ready_to_switch
        session.commit()
        assert recoverable_embedding_rebuild_ids(session) == [rebuild.id]

        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )

        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == 1


def test_failed_cancel_requested_rebuild_is_discoverable_for_recovery(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.cancel_requested = True
        session.commit()

        assert recoverable_embedding_rebuild_ids(session) == [rebuild.id]

        rebuild.cancel_requested = False
        session.commit()
        assert recoverable_embedding_rebuild_ids(session) == []


@pytest.mark.parametrize(
    "terminal_status",
    [
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    ],
)
def test_dispatch_task_skips_terminal_rebuilds(
    sync_session_factory,
    monkeypatch,
    terminal_status,
):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild_id = rebuild.id
        if terminal_status is EmbeddingRebuildStatus.cancelled:
            cancel_embedding_rebuild(session, rebuild_id, actor=ADMIN)
        run_embedding_rebuild(
            session,
            rebuild_id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )
        assert rebuild.status is terminal_status

    from app.tasks import embedding_rebuild_tasks as task_module

    calls = []
    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(
        task_module,
        "run_embedding_rebuild",
        lambda *_args, **_kwargs: calls.append("called"),
    )

    task_module.dispatch_embedding_rebuild.run(str(rebuild_id))

    assert calls == []


def test_rebuild_dispatch_uses_its_binding_pinned_provider_revision(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        provider = session.get(ModelProvider, new.provider_id)
        assert provider is not None
        pinned_revision_id = new.provider_revision_id
        provider.version = 2
        provider.api_base_url = "https://replacement.example/v1"
        provider.api_key_ciphertext = b"replacement-ciphertext"
        replacement_revision = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        )
        session.add(replacement_revision)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        assert rebuild is not None
        rebuild_id = rebuild.id
        session.commit()

    from app.tasks import embedding_rebuild_tasks as task_module

    seen_revision_ids: list[str] = []

    class FakeSnapshot:
        def __init__(self, revision_id):
            self.revision_id = revision_id

        def to_stage_state(self):
            return {"provider_revision_id": str(self.revision_id)}

    def snapshot_from_models(_cls, _binding, revision):
        seen_revision_ids.append(str(revision.id))
        return FakeSnapshot(revision.id)

    def resolve_binding(config_session, *, saved_snapshot):
        del saved_snapshot
        locked = config_session.scalar(
            select(ModelBinding)
            .where(ModelBinding.id == new.id)
            .with_for_update()
        )
        assert locked is not None
        return SimpleNamespace(client_config=new.id)

    class FakeEmbeddingClient:
        def __init__(self, *, config, gateway):
            self.binding_id = config
            del gateway

        async def embed(self, texts, **_kwargs):
            # The configuration session locked this row while creating the
            # client. A provider call must begin only after that lock is gone.
            with sync_session_factory() as probe:
                binding = probe.scalar(
                    select(ModelBinding)
                    .where(ModelBinding.id == self.binding_id)
                    .with_for_update(nowait=True)
                )
                assert binding is not None
            return [[1.0] + [0.0] * 1023 for _ in texts]

    def run_once(_session, _rebuild_id, *, embed=None, embed_many=None):
        del embed
        assert embed_many is not None
        return embed_many([], cancel_requested=lambda: False, heartbeat=lambda: None)

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(
        task_module.EmbeddingBindingSnapshot,
        "from_models",
        classmethod(snapshot_from_models),
    )
    monkeypatch.setattr(task_module, "resolve_embedding_binding", resolve_binding)
    monkeypatch.setattr(task_module, "EmbeddingClient", FakeEmbeddingClient)
    monkeypatch.setattr(task_module, "get_model_http_gateway", lambda: object())
    monkeypatch.setattr(task_module, "run_embedding_rebuild", run_once)

    task_module.dispatch_embedding_rebuild.run(str(rebuild_id))

    assert seen_revision_ids == [str(pinned_revision_id)]
    assert seen_revision_ids != [str(replacement_revision.id)]


def test_dispatch_failure_cannot_mark_new_owner_binding_failed(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        first = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        first.status = EmbeddingRebuildStatus.failed
        new.status = ModelBindingStatus.ready
        session.commit()
        second = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        first.status = EmbeddingRebuildStatus.queued
        first_id = first.id
        session.commit()

    from app.tasks import embedding_rebuild_tasks as task_module

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(
        task_module,
        "run_embedding_rebuild",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("worker failed")),
    )

    task_module.dispatch_embedding_rebuild.run(str(first_id))

    with sync_session_factory() as session:
        first = session.get(EmbeddingRebuildJob, first_id)
        second = session.get(EmbeddingRebuildJob, second.id)
        old = session.get(ModelBinding, old.id)
        new = session.get(ModelBinding, new.id)
        assert first.status is EmbeddingRebuildStatus.failed
        assert first.current_error == "embedding rebuild was superseded"
        assert second.status is EmbeddingRebuildStatus.queued
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.rebuilding


def _blocking_vector(started: Event, release: Event):
    started.set()
    if not release.wait(timeout=5):
        raise TimeoutError("test worker was not released")
    return [1.0] + [0.0] * 1023


@pytest.mark.asyncio
async def test_admin_rebuild_endpoints_survive_broker_dispatch_failure(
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
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    db_session.add(revision)
    await db_session.flush()
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "vector_text_version": "question-v1",
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
    }
    old = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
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
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=parameters,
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
    await db_session.flush()
    from tests.model_hub_support import record_binding_test

    await db_session.run_sync(lambda session: record_binding_test(session, new))
    control = await db_session.get(ModelPurposeControl, "question_embedding")
    if control is not None:
        control.mode = "managed"
        control.generation = max(int(control.generation), 1)
        control.active_binding_id = old.id
    await db_session.commit()
    calls = []

    def unavailable_dispatch(rebuild_id):
        calls.append(rebuild_id)
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(
        "app.api.settings.dispatch_embedding_rebuild.delay",
        unavailable_dispatch,
    )

    activated = await client.post(
        f"/api/v1/settings/model-bindings/{new.id}/activate",
        json={"version": new.config_version},
    )
    rebuild_id = activated.json()["rebuild"]["id"]
    status = await client.get(f"/api/v1/settings/embedding-rebuilds/{rebuild_id}")
    bindings = await client.get("/api/v1/settings/model-bindings")
    cancelled = await client.post(
        f"/api/v1/settings/embedding-rebuilds/{rebuild_id}/cancel"
    )

    assert activated.status_code == 202
    assert activated.json()["activated"] is False
    assert status.status_code == 200
    assert status.json()["status"] == "queued"
    assert bindings.status_code == 200
    assert bindings.json()[0]["latest_rebuild"] == status.json()
    assert cancelled.status_code == 200
    assert cancelled.json()["cancel_requested"] is True
    assert calls == [rebuild_id, rebuild_id]
