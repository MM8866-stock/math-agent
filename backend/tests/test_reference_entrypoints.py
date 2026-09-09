"""引用协议在实际导入控制和相似题查询入口的约束。"""

import asyncio
from threading import Event, Thread

import pytest
from sqlalchemy import func, select, text

from app.models import ImportJob, ModelBindingReference, ModelPurposeControl
from app.services.imports.control import retry_job
from app.services.questions import queries
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal
from tests.test_binding_references import ADMIN, _failed_job, _seed_namespace, _wait_for_lock
from tests.test_embedding_repository import _add_question_embedding, _seed_job
from tests.test_model_hub_gate_contracts import factory as factory


@pytest.mark.asyncio
async def test_similarity_entrypoint_rejects_disabled_purpose(factory):
    with factory() as db:
        _job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        question = _add_question_embedding(db, embedding_version=snapshot.embedding_version)
        db.get(ModelPurposeControl, "question_embedding").mode = "disabled"
        db.commit()
        question_id = question.id
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as rejected:
            await queries.similar_questions(db, question_id)
        assert rejected.value.code is ErrorCode.CONFIG_DISABLED


@pytest.mark.asyncio
async def test_similarity_discards_results_after_request_deadline(factory, monkeypatch):
    with factory() as db:
        _job, _candidates, snapshot = _seed_job(db, candidate_count=1)
        question = _add_question_embedding(db, embedding_version=snapshot.embedding_version)
        db.commit()
        question_id = question.id
    monkeypatch.setattr(queries, "SEARCH_DEADLINE_SECONDS", 0, raising=False)
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as rejected:
            await queries.similar_questions(db, question_id)
        assert rejected.value.code is ErrorCode.VERSION_CONFLICT
    with factory() as db:
        assert db.scalar(select(func.count()).select_from(ModelBindingReference).where(
            ModelBindingReference.owner_type == "search",
            ModelBindingReference.released_at.is_(None),
        )) == 0


def test_retry_entrypoint_waits_for_purpose_without_holding_job(factory):
    with factory() as setup:
        _current, retired, revision = _seed_namespace(setup, vector_count=0)
        job = _failed_job(setup, retired, revision)
        job_id = job.id
        setup.commit()
    started = Event()
    pid = []
    errors = []

    async def retry():
        async with TestSessionLocal() as db:
            pid.append(await db.scalar(text("SELECT pg_backend_pid()")))
            started.set()
            await retry_job(db, job_id=job_id, identity=ADMIN)

    def worker():
        try:
            asyncio.run(retry())
        except BaseException as error:
            errors.append(error)

    with factory() as blocker, factory() as observer:
        blocker.get(ModelPurposeControl, "question_embedding", with_for_update=True)
        thread = Thread(target=worker)
        thread.start()
        try:
            assert started.wait(5)
            _wait_for_lock(observer, pid[0])
            blocker.get(ImportJob, job_id, with_for_update={"nowait": True})
        finally:
            blocker.rollback()
            thread.join(5)
        assert not thread.is_alive()
    assert not errors
