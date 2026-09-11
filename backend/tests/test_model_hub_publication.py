from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event, Lock
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelBindingReference,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
    ReviewPolicy,
)
from app.services.questions.embedding_text import embedding_content_hash
from app.services.questions.fingerprint import question_fingerprint
from app.services.imports.stages import route as route_module
from app.services.questions import publication as publication_service
from app.services.questions.publication import (
    commit_publication,
    prepare_publication,
    publish_candidate_with_retries,
    read_publication_inputs,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL, USER_ID


pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _vector(first: float = 1.0) -> list[float]:
    return [first] + [0.0] * 1023


def _content(candidate_or_question) -> dict[str, object]:
    return {
        "question_type": candidate_or_question.question_type.value,
        "stem_text": candidate_or_question.stem_text,
        "options_json": candidate_or_question.options_json,
        "formulas": candidate_or_question.formulas,
    }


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


def _policy() -> ReviewPolicy:
    return ReviewPolicy(
        version=1,
        auto_approve_enabled=True,
        auto_approve_min_confidence=Decimal("0.9500"),
        provisional_min_confidence=Decimal("0.8000"),
        random_sample_rate=Decimal("0"),
        similar_candidate_threshold=Decimal("0.9200"),
        auto_duplicate_threshold=Decimal("0.9800"),
        is_current=True,
        created_by=USER_ID,
    )


def _managed_fixture(session, *, stem: str = "同空间发布题"):
    provider = ModelProvider(
        display_name=f"publication-provider-{uuid.uuid4()}",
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
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=_parameters(),
        embedding_version=f"question-v1:{uuid.uuid4()}",
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(binding)
    session.flush()
    control = session.get(ModelPurposeControl, "question_embedding")
    assert control is not None
    control.mode = "managed"
    control.generation = 1
    control.active_binding_id = binding.id
    control.corpus_revision = 0
    session.add(_policy())

    batch = ImportBatch(
        created_by=USER_ID,
        source="local_upload",
        input_payload={},
    )
    paper = Paper(paper_title=f"发布测试-{uuid.uuid4()}", source_provider="local_upload")
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        stage_inputs={
            "embedding_binding_snapshot": {
                "embedding_version": binding.embedding_version,
            }
        },
    )
    session.add(job)
    session.flush()
    paper.current_result_job_id = job.id
    content = {
        "question_type": QuestionType.subjective,
        "stem_text": stem,
        "options_json": None,
        "formulas": None,
    }
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.subjective,
        stem_text=stem,
        options_json=None,
        answer_text="x=1",
        solution_text="proof",
        formulas=None,
        content_fingerprint=question_fingerprint(content),
        confidence=Decimal("0.9900"),
        hard_gate_failed=False,
        status=CandidateStatus.processing,
    )
    session.add(candidate)
    session.flush()
    session.add(
        QuestionEmbedding(
            candidate_id=candidate.id,
            embedding_model=binding.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=binding.embedding_version,
            content_hash=embedding_content_hash(_content(candidate)),
            embedding=_vector(),
        )
    )
    session.commit()
    return provider, revision, binding, job, candidate


def _add_formal_question(session, *, binding, candidate, vector=None) -> Question:
    question = Question(
        question_type=candidate.question_type,
        stem_text=candidate.stem_text,
        options_json=candidate.options_json,
        answer_text=candidate.answer_text,
        solution_text=candidate.solution_text,
        formulas=candidate.formulas,
        content_fingerprint=candidate.content_fingerprint,
        quality_status=QuestionQuality.active,
    )
    session.add(question)
    session.flush()
    session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model=binding.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=binding.embedding_version,
            content_hash=embedding_content_hash(_content(question)),
            embedding=vector or _vector(),
        )
    )
    session.flush()
    return question


def _prepared_snapshot(session, candidate_id: uuid.UUID):
    inputs = read_publication_inputs(session, candidate_id)
    return prepare_publication(
        inputs.candidate,
        inputs.selection,
        inputs.policy,
        inputs.corpus_revision,
        vectorizer=None,
        embedding_version=inputs.embedding_version,
        existing_vector=inputs.existing_vector,
        existing_vector_hash=inputs.existing_vector_hash,
    )


def test_publish_reprepares_after_embedding_switch(sync_session_factory):
    with sync_session_factory() as session:
        _provider, revision, old, _job, candidate = _managed_fixture(session)
        old_snapshot = _prepared_snapshot(session, candidate.id)

        new = ModelBinding(
            purpose="question_embedding",
            provider_id=old.provider_id,
            provider_revision_id=revision.id,
            model_name=old.model_name,
            parameters=_parameters(),
            embedding_version=f"question-v2:{uuid.uuid4()}",
            config_version=2,
            status=ModelBindingStatus.ready,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(new)
        session.flush()
        old.status = ModelBindingStatus.retired
        # Retire first, as the activation service does: ORM UPDATE ordering is
        # by UUID and must not choose the winner of the immediate active index.
        session.flush()
        new.status = ModelBindingStatus.active
        control = session.get(ModelPurposeControl, "question_embedding")
        assert control is not None
        control.active_binding_id = new.id
        control.generation += 1
        duplicate = _add_formal_question(
            session,
            binding=new,
            candidate=candidate,
        )
        session.commit()

        with pytest.raises(BusinessError) as raised:
            commit_publication(session, old_snapshot, actor=None)
        assert raised.value.code is ErrorCode.PUBLICATION_SNAPSHOT_STALE
        session.rollback()

        publication = publish_candidate_with_retries(
            session,
            candidate.id,
            vectorizer=lambda _text: _vector(),
        )
        session.commit()

        assert publication.question_id == duplicate.id
        relation = session.scalar(
            select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id)
        )
        assert relation is not None
        assert relation.question_id == duplicate.id
        assert session.get(QuestionCandidate, candidate.id).status is CandidateStatus.duplicate


def test_route_vectorizer_reloads_active_binding_after_a_switch(
    sync_session_factory,
    monkeypatch,
):
    """Each P1 call must resolve the active binding, not reuse the prior client."""
    with sync_session_factory() as session:
        _provider, revision, old, _job, _candidate = _managed_fixture(session)
        old_id = old.id

        def active_snapshot(resolve_session):
            control = resolve_session.get(
                ModelPurposeControl,
                "question_embedding",
            )
            assert control is not None
            binding_id = control.active_binding_id
            assert binding_id is not None
            return SimpleNamespace(
                to_stage_state=lambda: {"binding_id": str(binding_id)},
            )

        def resolve_binding(_resolve_session, *, saved_snapshot):
            return SimpleNamespace(client_config=saved_snapshot["binding_id"])

        seen_binding_ids: list[str] = []

        class FakeEmbeddingClient:
            def __init__(self, *, config, gateway):
                del gateway
                self.binding_id = config

            async def embed(self, _texts):
                seen_binding_ids.append(self.binding_id)
                return [_vector()]

        monkeypatch.setattr(route_module, "active_embedding_snapshot", active_snapshot)
        monkeypatch.setattr(route_module, "resolve_embedding_binding", resolve_binding)
        monkeypatch.setattr(route_module, "EmbeddingClient", FakeEmbeddingClient)
        monkeypatch.setattr(route_module, "get_model_http_gateway", lambda: object())

        vectorize = route_module._current_embedding_vectorizer(session)
        assert vectorize("first") == _vector()

        new = ModelBinding(
            purpose="question_embedding",
            provider_id=old.provider_id,
            provider_revision_id=revision.id,
            model_name=old.model_name,
            parameters=_parameters(),
            embedding_version=f"question-v2:{uuid.uuid4()}",
            config_version=2,
            status=ModelBindingStatus.ready,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(new)
        session.flush()
        old.status = ModelBindingStatus.retired
        session.flush()
        new.status = ModelBindingStatus.active
        control = session.get(ModelPurposeControl, "question_embedding")
        assert control is not None
        control.active_binding_id = new.id
        control.generation += 1
        session.commit()

        assert vectorize("second") == _vector()
        assert seen_binding_ids == [str(old_id), str(new.id)]


def test_two_publishers_see_the_committed_predecessor(
    sync_session_factory,
    monkeypatch,
):
    """The second publisher retries its stale snapshot and routes to T1's row."""
    with sync_session_factory() as session:
        _provider, _revision, binding, job, first_candidate = _managed_fixture(
            session,
            stem="同义并发发布题",
        )
        second_candidate = QuestionCandidate(
            import_job_id=job.id,
            source_order=2,
            question_no="2",
            question_type=first_candidate.question_type,
            stem_text=first_candidate.stem_text,
            options_json=first_candidate.options_json,
            answer_text=first_candidate.answer_text,
            solution_text=first_candidate.solution_text,
            formulas=first_candidate.formulas,
            content_fingerprint=first_candidate.content_fingerprint,
            confidence=first_candidate.confidence,
            hard_gate_failed=False,
            status=CandidateStatus.processing,
        )
        session.add(second_candidate)
        session.flush()
        session.add(
            QuestionEmbedding(
                candidate_id=second_candidate.id,
                embedding_model=binding.model_name,
                embedding_dimension=1024,
                output_dtype="float",
                embedding_version=binding.embedding_version,
                content_hash=embedding_content_hash(_content(second_candidate)),
                embedding=_vector(),
            )
        )
        session.commit()
        first_snapshot = _prepared_snapshot(session, first_candidate.id)
        second_candidate_id = second_candidate.id

    first_match_started = Event()
    release_first = Event()
    second_p0_started = Event()
    second_commit_entered = Event()
    release_second_commit = Event()
    match_lock = Lock()
    original_matches = publication_service._matches
    original_commit = publication_service.commit_publication
    original_read_inputs = publication_service.read_publication_inputs
    match_calls = 0
    second_commit_attempts = 0

    def block_first_match(*args, **kwargs):
        nonlocal match_calls
        with match_lock:
            match_calls += 1
            is_first = match_calls == 1
        if is_first:
            first_match_started.set()
            assert release_first.wait(5)
        return original_matches(*args, **kwargs)

    def track_second_commit(db, snapshot, actor, **kwargs):
        nonlocal second_commit_attempts
        if snapshot.candidate_id == second_candidate_id:
            second_commit_attempts += 1
            second_commit_entered.set()
            assert release_second_commit.wait(5)
        return original_commit(db, snapshot, actor, **kwargs)

    def track_second_p0(db, candidate_id, *args, **kwargs):
        if candidate_id == second_candidate_id:
            second_p0_started.set()
        return original_read_inputs(db, candidate_id, *args, **kwargs)

    monkeypatch.setattr(publication_service, "_matches", block_first_match)
    monkeypatch.setattr(publication_service, "commit_publication", track_second_commit)
    monkeypatch.setattr(publication_service, "read_publication_inputs", track_second_p0)

    def publish_first():
        with sync_session_factory() as session:
            result = publication_service.commit_publication(
                session,
                first_snapshot,
                actor=None,
            )
            session.commit()
            return result

    def publish_second():
        with sync_session_factory() as session:
            return publication_service.publish_candidate_with_retries(
                session,
                second_candidate_id,
                vectorizer=None,
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first_future = executor.submit(publish_first)
        assert first_match_started.wait(5)
        second_future = executor.submit(publish_second)
        assert second_p0_started.wait(5)
        assert not second_future.done()
        release_first.set()
        first = first_future.result(timeout=5)
        assert second_commit_entered.wait(5)
        try:
            with sync_session_factory() as session:
                formal = session.get(Question, first.question_id)
                stored = session.scalar(
                    select(QuestionEmbedding).where(
                        QuestionEmbedding.question_id == first.question_id,
                    )
                )
                assert formal is not None
                assert stored is not None
                assert stored.content_hash == embedding_content_hash(_content(formal))
            release_second_commit.set()
            second = second_future.result(timeout=5)
        finally:
            release_second_commit.set()

    assert first.question_id is not None
    assert second.question_id == first.question_id
    assert second_commit_attempts == 1
    with sync_session_factory() as session:
        assert session.scalar(select(func.count(Question.id))) == 1
        second_candidate = session.get(QuestionCandidate, second_candidate_id)
        assert second_candidate is not None
        assert second_candidate.status is CandidateStatus.duplicate
        assert second_candidate.duplicate_of_question_id == first.question_id
        assert session.scalar(
            select(PaperQuestion).where(
                PaperQuestion.candidate_id == second_candidate_id,
            )
        ) is not None


@pytest.mark.parametrize("mutation", ["candidate", "policy"])
def test_publish_rejects_changed_candidate_or_policy(sync_session_factory, mutation):
    with sync_session_factory() as session:
        _provider, _revision, _binding, _job, candidate = _managed_fixture(session)
        snapshot = _prepared_snapshot(session, candidate.id)
        if mutation == "candidate":
            candidate.stem_text = "发布前被其他用户修改"
            candidate.content_fingerprint = question_fingerprint(
                {
                    "question_type": candidate.question_type,
                    "stem_text": candidate.stem_text,
                    "options_json": candidate.options_json,
                    "formulas": candidate.formulas,
                }
            )
        else:
            policy = session.scalar(select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True)))
            assert policy is not None
            policy.version = 2
        session.commit()

        with pytest.raises(BusinessError) as raised:
            commit_publication(session, snapshot, actor=None)
        assert raised.value.code is ErrorCode.PUBLICATION_SNAPSHOT_STALE
        session.rollback()
        assert session.scalar(select(func.count(Question.id))) == 0
        assert session.scalar(select(func.count(PaperQuestion.id))) == 0
        assert session.scalar(select(func.count(AuditEvent.id))) == 0


def test_publication_transaction_deadline_rolls_back_before_any_write(
    sync_session_factory,
):
    """P2 must recheck its injected deadline before any publication side effect."""

    with sync_session_factory() as session:
        _provider, _revision, _binding, _job, candidate = _managed_fixture(session)
        snapshot = _prepared_snapshot(session, candidate.id)
        clock_values = iter((0.0, 10.0))

        with pytest.raises(BusinessError) as raised:
            commit_publication(
                session,
                snapshot,
                actor=None,
                clock=lambda: next(clock_values),
                deadline_at=10.0,
            )

        assert raised.value.code is ErrorCode.PUBLICATION_SNAPSHOT_STALE
        session.rollback()
        assert session.scalar(select(func.count(Question.id))) == 0
        assert session.scalar(select(func.count(PaperQuestion.id))) == 0
        assert session.scalar(select(func.count(AuditEvent.id))) == 0
        assert session.get(QuestionCandidate, candidate.id).status is CandidateStatus.processing


def test_publication_retries_stale_snapshots_at_most_three_times(
    sync_session_factory,
    monkeypatch,
):
    """P5 recreates P0/P2 at most three times and releases every P0 reference."""

    with sync_session_factory() as session:
        _provider, _revision, binding, _job, candidate = _managed_fixture(session)
        commit_attempts = 0

        def always_stale(_db, _snapshot, _actor, **_kwargs):
            nonlocal commit_attempts
            commit_attempts += 1
            raise BusinessError(
                ErrorCode.PUBLICATION_SNAPSHOT_STALE,
                "injected stale publication snapshot",
            )

        monkeypatch.setattr(publication_service, "commit_publication", always_stale)

        with pytest.raises(BusinessError) as raised:
            publish_candidate_with_retries(
                session,
                candidate.id,
                vectorizer=None,
                max_attempts=99,
            )

        assert raised.value.code is ErrorCode.PUBLICATION_SNAPSHOT_STALE
        assert commit_attempts == 3
        session.rollback()
        assert session.scalar(select(func.count(Question.id))) == 0
        assert session.scalar(select(func.count(PaperQuestion.id))) == 0
        assert session.get(QuestionCandidate, candidate.id).status is CandidateStatus.processing
        assert session.scalar(
            select(func.count(ModelBindingReference.id)).where(
                ModelBindingReference.binding_id == binding.id,
                ModelBindingReference.released_at.is_(None),
            )
        ) == 0


@pytest.mark.parametrize("invalid", ["missing", "stale_hash", "zero_vector"])
def test_publication_rejects_incomplete_current_namespace(sync_session_factory, invalid):
    """An unavailable current vector must never become a no-duplicate result."""
    with sync_session_factory() as session:
        _, _, binding, _, candidate = _managed_fixture(session)
        existing = _add_formal_question(session, binding=binding, candidate=candidate)
        stored = session.scalar(select(QuestionEmbedding).where(
            QuestionEmbedding.question_id == existing.id,
        ))
        if invalid == "missing":
            session.delete(stored)
        elif invalid == "stale_hash":
            stored.content_hash = "0" * 64
        else:
            stored.embedding = [0.0] * 1024
        session.commit()
        snapshot = _prepared_snapshot(session, candidate.id)
        with pytest.raises(BusinessError) as caught:
            commit_publication(session, snapshot, actor=None)
        assert caught.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE
        session.rollback()
        assert session.scalar(select(func.count(Question.id))) == 1
        assert session.scalar(select(func.count(PaperQuestion.id))) == 0
        assert session.get(QuestionCandidate, candidate.id).status is CandidateStatus.processing


def test_reprocess_publication_replay_keeps_its_committed_result(sync_session_factory):
    """A deferred source relation cannot be lost when routing resumes later."""
    with sync_session_factory() as session:
        _, _, binding, job, candidate = _managed_fixture(session)
        job.job_type = ImportJobType.resplit
        session.commit()
        first = publish_candidate_with_retries(
            session, candidate.id, vectorizer=None, link_relation=False,
        )
        session.commit()
        assert first.question_id is not None
        assert session.scalar(select(func.count(PaperQuestion.id))) == 0
        _add_formal_question(session, binding=binding, candidate=candidate)
        session.commit()

        resumed = publish_candidate_with_retries(
            session, candidate.id, vectorizer=None, link_relation=False,
        )
        session.commit()
        session.expire_all()
        assert resumed.question_id == first.question_id
        assert session.get(QuestionCandidate, candidate.id).status is CandidateStatus.approved
        assert session.scalar(select(func.count(Question.id))) == 2
        assert session.scalar(select(func.count(AuditEvent.id)).where(
            AuditEvent.action == "question.published",
        )) == 1


def test_publication_orchestrator_never_commits_callers_pending_writes(sync_session_factory):
    with sync_session_factory() as session:
        _, _, _, _, candidate = _managed_fixture(session)
        marker = Paper(paper_title="not-owned-by-publication", source_provider="local_upload")
        session.add(marker)
        publish_candidate_with_retries(session, candidate.id, vectorizer=None)
        session.rollback()
    with sync_session_factory() as check:
        assert check.scalar(select(Paper.id).where(
            Paper.paper_title == "not-owned-by-publication",
        )) is None


def test_publication_preparation_has_committed_bounded_reference(sync_session_factory):
    with sync_session_factory() as session:
        _, _, binding, _, candidate = _managed_fixture(session)
        session.execute(delete(QuestionEmbedding).where(
            QuestionEmbedding.candidate_id == candidate.id,
        ))
        session.commit()
        seen = []

        def vectorize(_text):
            with sync_session_factory() as probe:
                refs = list(probe.scalars(select(ModelBindingReference).where(
                    ModelBindingReference.binding_id == binding.id,
                    ModelBindingReference.owner_type == "search",
                    ModelBindingReference.released_at.is_(None),
                )))
                assert len(refs) == 1
                assert refs[0].expires_at is not None
                seen.append(refs[0].id)
                # P0 must be committed, including the purpose/binding locks.
                probe.scalar(select(ModelPurposeControl).where(
                    ModelPurposeControl.purpose == "question_embedding",
                ).with_for_update(nowait=True))
            return _vector()

        result = publish_candidate_with_retries(session, candidate.id, vectorizer=vectorize)
        session.commit()
        assert result.question_id is not None
        assert len(seen) == 1
        session.expire_all()
        assert session.get(ModelBindingReference, seen[0]).released_at is not None


def test_llm_gate_precedes_duplicate_route(sync_session_factory):
    with sync_session_factory() as session:
        _provider, _revision, binding, _job, candidate = _managed_fixture(session)
        candidate.hard_gate_failed = True
        candidate.split_evidence = {"hard_gate_reasons": ["llm_split_requires_review"]}
        duplicate = _add_formal_question(session, binding=binding, candidate=candidate)
        session.commit()

        publication = publish_candidate_with_retries(
            session,
            candidate.id,
            vectorizer=lambda _text: _vector(),
        )
        session.commit()

        assert publication.question_id is None
        saved = session.get(QuestionCandidate, candidate.id)
        assert saved.status is CandidateStatus.review_required
        assert saved.duplicate_of_question_id is None
        assert saved.duplicate_evidence["suggested_duplicate"]["question_id"] == str(duplicate.id)
        assert saved.duplicate_evidence["suggested_duplicate"]["similarity"] >= 0.999
        assert session.scalar(
            select(PaperQuestion).where(PaperQuestion.candidate_id == candidate.id)
        ) is None
        assert duplicate.id is not None


def test_manual_approval_is_not_replay_of_earlier_review_route(sync_session_factory):
    with sync_session_factory() as db:
        _provider, _revision, _binding, _job, candidate = _managed_fixture(db)
        candidate.hard_gate_failed = True
        candidate.split_evidence = {"hard_gate_reasons": ["llm_split_requires_review"]}
        db.commit()
        pending = publish_candidate_with_retries(db, candidate.id, vectorizer=None)
        assert pending.question_id is None
        db.commit()
        approved = publish_candidate_with_retries(db, candidate.id, vectorizer=None, human_approved=True)
        assert approved.question_id is not None
        assert db.get(QuestionCandidate, candidate.id).status is CandidateStatus.approved
        assert db.get(Question, approved.question_id).quality_status is QuestionQuality.active
        repeated = publish_candidate_with_retries(db, candidate.id, vectorizer=None, human_approved=True)
        assert repeated.question_id == approved.question_id


def test_publication_side_effects_rollback_together(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        _provider, _revision, _binding, _job, candidate = _managed_fixture(session)
        snapshot = _prepared_snapshot(session, candidate.id)

        def fail_after_formal_insert(db, **_kwargs):
            db.add(
                Question(
                    question_type=QuestionType.subjective,
                    stem_text="must roll back",
                    content_fingerprint="f" * 64,
                    quality_status=QuestionQuality.active,
                )
            )
            db.flush()
            raise RuntimeError("injected publication failure")

        monkeypatch.setattr(publication_service, "publish_candidate", fail_after_formal_insert)
        with pytest.raises(RuntimeError):
            commit_publication(session, snapshot, actor=None)
        session.rollback()

        assert session.scalar(select(func.count(Question.id))) == 0
        assert session.scalar(select(func.count(QuestionEmbedding.id))) == 1
        assert session.scalar(select(func.count(PaperQuestion.id))) == 0
        assert session.scalar(select(func.count(AuditEvent.id))) == 0
