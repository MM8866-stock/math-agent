"""真实写回、owner 校验与分批持久化的引用回归。"""

import uuid

import pytest
from sqlalchemy import func, select

from app.models import ImportJob, ModelBinding, ModelBindingReference, QuestionEmbedding
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.settings.binding_references import acquire_reference, rotate_execution_token
from app.services.settings.embedding_rebuilds import cleanup_binding_vectors
from app.utils.errors import BusinessError, ErrorCode
from tests.test_binding_references import ADMIN, _failed_job, _seed_namespace
from tests.test_embedding_repository import _seed_job
from tests.test_model_hub_gate_contracts import factory as factory


def test_worker_cannot_write_using_a_replaced_reference_token(factory):
    with factory() as db:
        job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        handle = acquire_reference(
            db, binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id,
            owner_type="import_job", owner_id=job.id, execution_token=uuid.uuid4(), expires_at=None,
        )
        job_id = job.id
        db.commit()

    class Client:
        async def embed(self, texts, **kwargs):
            with factory() as other:
                rotate_execution_token(other, handle.id, actor=ADMIN)
                other.commit()
            return [[1.0] + [0.0] * 1023 for _ in texts]

    with factory() as db:
        with pytest.raises(ImportStageError) as rejected:
            run_embedding(db, job_id, client_factory=lambda _config: Client())
        assert rejected.value.code == "VERSION_CONFLICT"
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(QuestionEmbedding)) == 0
        assert db.get(ImportJob, job_id).status.value == "running"


def test_reference_rejects_nonexistent_persistent_owner(factory):
    with factory() as db:
        _current, retired, revision = _seed_namespace(db, vector_count=0)
        with pytest.raises(BusinessError) as rejected:
            acquire_reference(
                db, binding_id=retired.id, provider_revision_id=revision.id,
                owner_type="import_job", owner_id=uuid.uuid4(),
                execution_token=uuid.uuid4(), expires_at=None,
            )
        assert rejected.value.code is ErrorCode.RESOURCE_NOT_FOUND


def test_reference_rejects_owner_snapshot_mismatch(factory):
    with factory() as db:
        current, retired, revision = _seed_namespace(db, vector_count=0)
        job = _failed_job(db, retired, revision)
        with pytest.raises(BusinessError) as rejected:
            acquire_reference(
                db, binding_id=current.id, provider_revision_id=revision.id,
                owner_type="import_job", owner_id=job.id,
                execution_token=uuid.uuid4(), expires_at=None,
            )
        assert rejected.value.code is ErrorCode.VERSION_CONFLICT


def test_cleanup_keeps_committed_first_batch_after_process_crash(factory, monkeypatch):
    with factory() as db:
        _current, retired, _revision = _seed_namespace(db, vector_count=1500)
        binding_id, namespace = retired.id, retired.embedding_version
        db.commit()
    with factory() as db:
        commit = db.commit
        commits = 0

        def crash_after_first_batch():
            nonlocal commits
            commit()
            commits += 1
            if commits == 2:
                raise RuntimeError("crash after durable first batch")

        monkeypatch.setattr(db, "commit", crash_after_first_batch)
        with pytest.raises(RuntimeError, match="durable first batch"):
            cleanup_binding_vectors(db, binding_id, actor=ADMIN)
    with factory() as db:
        assert db.get(ModelBinding, binding_id).vector_storage_state == "cleaning"
        assert db.scalar(select(func.count()).select_from(QuestionEmbedding).where(
            QuestionEmbedding.embedding_version == namespace,
        )) == 500
        assert cleanup_binding_vectors(db, binding_id, actor=ADMIN) == 500
        assert db.get(ModelBinding, binding_id).vector_storage_state == "cleaned"
        assert cleanup_binding_vectors(db, binding_id, actor=ADMIN) == 0


def test_cached_old_owner_cannot_release_new_execution(factory):
    from app.services.settings.binding_references import release_reference

    with factory() as db:
        _current, retired, revision = _seed_namespace(db, vector_count=0)
        job = _failed_job(db, retired, revision)
        handle = acquire_reference(
            db, binding_id=retired.id, provider_revision_id=revision.id,
            owner_type="import_job", owner_id=job.id, execution_token=uuid.uuid4(), expires_at=None,
        )
        db.commit()
    with factory() as old:
        cached = old.get(ModelBindingReference, handle.id)
        with factory() as new:
            token = rotate_execution_token(new, handle.id, actor=ADMIN)
            new.commit()
        with pytest.raises(BusinessError):
            release_reference(old, handle.id, cached.execution_token, "old-worker")
        old.rollback()
    with factory() as db:
        reference = db.get(ModelBindingReference, handle.id)
        assert reference.execution_token == token
        assert reference.released_at is None


def test_worker_retry_stops_after_reference_token_replacement(factory, monkeypatch):
    import httpx
    from app.clients.embedding import EmbeddingClient
    from app.services.settings.model_providers import ModelProviderHttpGateway

    with factory() as db:
        job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        handle = acquire_reference(
            db, binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id,
            owner_type="import_job", owner_id=job.id, execution_token=uuid.uuid4(), expires_at=None,
        )
        job_id = job.id
        db.commit()
    calls = []

    class Resolver:
        async def resolve(self, hostname, port):
            return ("93.184.216.34",)

    def upstream(request):
        calls.append(request)
        with factory() as db:
            rotate_execution_token(db, handle.id, actor=ADMIN)
            db.commit()
        return httpx.Response(503, json={})

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(upstream))
    with factory() as db:
        with pytest.raises(ImportStageError):
            run_embedding(db, job_id, client_factory=lambda config: EmbeddingClient(config=config, gateway=gateway))
    assert len(calls) == 1
