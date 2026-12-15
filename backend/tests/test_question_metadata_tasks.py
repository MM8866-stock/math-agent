"""Celery 任务体：对账补派/收敛，以及执行任务在测试库上真实落状态。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import Question, QuestionQuality, QuestionType
from app.models.question_metadata import QuestionMetadataRun
from app.services.metadata import budget, jobs
from app.services.metadata.import_config import MODEL_CONFIG_SCHEMA
from app.tasks import question_metadata_tasks as tasks
from tests.conftest import TEST_DB_SYNC_URL, TEST_DB_URL
from tests.test_question_metadata_concurrency import (
    SCOPE,
    enable_metadata,
    in_past,
    make_question,
    start_run,
)


class StubDispatcher:
    """记录派发的假 dispatcher；不连接 broker。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def delay(self, value: str) -> None:
        self.calls.append(value)


async def test_reconcile_dispatches_queued_and_settles_expired_work(
    monkeypatch, db_session
):
    enable_metadata(monkeypatch)
    stub = StubDispatcher()
    monkeypatch.setattr(tasks, "dispatch_metadata_run", stub)
    question = await make_question(db_session)

    queued = await start_run(db_session, question, key="reconcile-queued")
    expired = await start_run(
        db_session, await make_question(db_session), key="reconcile-expired"
    )
    expired_claim = await jobs.claim_run(
        db_session, worker_id="worker-expired", run_id=expired.id
    )
    assert expired_claim is not None
    expired.lease_expires_at = in_past()

    overdue = await start_run(
        db_session, await make_question(db_session), key="reconcile-overdue"
    )
    overdue_claim = await jobs.claim_run(
        db_session, worker_id="worker-overdue", run_id=overdue.id
    )
    assert overdue_claim is not None
    reservation = await budget.reserve_call(
        db_session,
        run=overdue,
        kind="analyze",
        generation=overdue_claim.generation,
        lease_seconds=-5,
    )
    assert reservation is not None
    overdue.deadline_at = in_past()
    await db_session.flush()

    summary = await tasks._reconcile(db_session)

    assert sorted(stub.calls) == sorted([str(queued.id), str(expired.id)])
    assert summary == {
        "dispatched_queued": 1,
        "redispatched_expired": 1,
        "deadline_failed": 1,
        "unknown_reservations": 1,
    }
    # 补派只负责发消息，不代替 worker 领取；过期租约交给重新领取生成新代次。
    assert queued.status == "queued"
    assert expired.status == "running"
    assert queued.generation == 0 and expired.generation == expired_claim.generation
    # 超时收敛与过期预约结算都留下明确原因，且预算不回收。
    assert overdue.status == "failed"
    assert overdue.error_code == "metadata_deadline_exceeded"
    assert overdue.stop_reason == "deadline_exceeded"
    assert reservation.status == "unknown"
    assert (await budget.budget_state(db_session, overdue.id)).used_calls == 1


def test_execute_task_body_claims_run_and_persists_failure(
    monkeypatch, clean_business_tables
):
    sync_engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=sync_engine, expire_on_commit=False)
    try:
        with factory() as session:
            question = Question(
                question_type=QuestionType.subjective,
                stem_text="任务体的题目",
                content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
                subject="math",
                stage="高一",
                quality_status=QuestionQuality.active,
            )
            session.add(question)
            session.flush()
            run = QuestionMetadataRun(
                question_id=question.id,
                question_version=1,
                course_scope=SCOPE,
                input_snapshot={},
                input_hash="a" * 64,
                config_snapshot={"model_config_schema": MODEL_CONFIG_SCHEMA, "model": None, "review_model": None},
                status="queued",
                generation=0,
                idempotency_key=f"task-{uuid.uuid4().hex}",
                enqueued_at=datetime.now(timezone.utc),
            )
            session.add(run)
            session.flush()
            run_id = run.id
            session.commit()

        async_engine = create_async_engine(TEST_DB_URL, poolclass=NullPool)
        async_factory = async_sessionmaker(bind=async_engine, expire_on_commit=False)
        monkeypatch.setattr(tasks, "_session_factory", lambda: (async_engine, async_factory))

        # 直接调用任务体：内部 asyncio.run + 测试库引擎，全部收敛写回 run。
        assert tasks.dispatch_metadata_run(str(run_id)) == "failed"

        with factory() as session:
            stored = session.get(QuestionMetadataRun, run_id)
            assert stored is not None
            assert stored.status == "failed"
            assert stored.error_code == "metadata_model_unavailable"
            assert stored.generation == 1
            assert stored.first_claimed_at is not None
            assert stored.finished_at is not None
            assert stored.lease_owner is None
            assert stored.lease_expires_at is None

        # 重复投递不会重复执行：任务已被终结，领取不到。
        assert tasks.dispatch_metadata_run(str(run_id)) == "not_claimed"
    finally:
        sync_engine.dispose()
