"""取消请求在阶段以 superseded/正常返回退出时，调度器必须完成取消收尾。

真实缺陷：zjw 逐题识别阶段里 `_prepare_question` / `_publish_candidates` 只探测
`cancel_requested` 就抛 `ImportStageSuperseded`，不写终态；`run_import_job` 原先
只 `rollback + return False`，于是 job/item 一直停在 `running`，批次已是 `cancelled`，
全局对账又要等 2 小时阶段租约过期才会再派发。

本文件直接调用真实 `run_import_job` 与 `parse_tasks.dispatch_import_job`，
只把阶段执行体换成「在独立事务里置 cancel 标记」的替身；取消标记一律在阶段
执行期间（`run_import_job` 的入口取消检查之后）才写入，复现真实窗口。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus as Execution,
    ImportBatchItem,
    ImportBatchItemStatus as ItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.tasks import batch_tasks, parse_tasks
from app.tasks.import_pipeline import dispatcher
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

TERMINAL_SENTINEL = datetime(2020, 1, 1, tzinfo=timezone.utc)
PIPELINE = {"pipeline_version": "zjw-question-llm-v1"}
UNEXPECTED_STAGE = "extracting_questions"
UNEXPECTED_CODE = "IMPORT_STAGE_UNEXPECTED"


@pytest.fixture
def sync_factory():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


def _lease_state() -> dict:
    return {
        "status": "running",
        "attempt_token": str(uuid.uuid4()),
        "attempt_expires_at": (
            datetime.now(timezone.utc) + timedelta(hours=2)
        ).isoformat(),
    }


def seed_cancelled_batch(factory):
    """批次已取消（取消阶段一已提交），第 2 份仍在跑，第 3 份排队。

    取消标记此刻尚未写入：它在第 2 份的阶段执行期间才到达（真实窗口）。
    """
    with factory() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload=dict(PIPELINE),
            discovery_status=ImportBatchDiscoveryStatus.completed,
            execution_status=Execution.cancelled,
        )
        db.add(batch)
        db.flush()
        papers = []
        for order in range(1, 4):
            paper = Paper(
                paper_title=f"Paper {order}", subject="math", source_provider="zjw"
            )
            db.add(paper)
            db.flush()
            papers.append(paper)
        first = ImportJob(
            batch_id=batch.id,
            paper_id=papers[0].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
            finished_at=datetime.now(timezone.utc),
        )
        second = ImportJob(
            batch_id=batch.id,
            paper_id=papers[1].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs=dict(PIPELINE),
            stage_states={"extracting_questions": _lease_state()},
            cancel_requested=False,
        )
        db.add_all([first, second])
        db.flush()
        db.add_all(
            [
                ImportBatchItem(
                    batch_id=batch.id,
                    source_order=1,
                    source_url="https://zujuan.xkw.com/gzsx/shijuan/1p1.html",
                    paper_id=papers[0].id,
                    status=ItemStatus.awaiting_review,
                    job_id=first.id,
                ),
                ImportBatchItem(
                    batch_id=batch.id,
                    source_order=2,
                    source_url="https://zujuan.xkw.com/gzsx/shijuan/2p1.html",
                    paper_id=papers[1].id,
                    status=ItemStatus.running,
                    job_id=second.id,
                ),
                ImportBatchItem(
                    batch_id=batch.id,
                    source_order=3,
                    source_url="https://zujuan.xkw.com/gzsx/shijuan/3p1.html",
                    paper_id=papers[2].id,
                    status=ItemStatus.queued,
                ),
            ]
        )
        db.commit()
        return batch.id, second.id


@pytest.fixture
def dispatch_probe(monkeypatch, sync_factory):
    """把 parse_tasks 包装器接到测试库，并记录任何派发。"""
    dispatched: list[str] = []
    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        parse_tasks,
        "try_dispatch_import_job",
        lambda job_id, **_: dispatched.append(str(job_id)),
    )
    monkeypatch.setattr(
        batch_tasks.advance_import_batch_task,
        "delay",
        lambda batch_id: dispatched.append(str(batch_id)),
    )
    return dispatched


def run_wrapper(job_id):
    parse_tasks.dispatch_import_job(str(job_id))


def set_cancel_requested(factory, job_id):
    """独立事务里置取消标记，模拟取消接口阶段二。"""
    with factory() as other:
        other.get(ImportJob, job_id).cancel_requested = True
        other.commit()


def stage_that_raises(factory, *, request_cancel, calls):
    """阶段执行中置 cancel 标记（可选），再以 superseded 退出。"""

    def fake_stage(db, job_id):
        calls.append(str(job_id))
        if request_cancel:
            set_cancel_requested(factory, job_id)
        raise ImportStageSuperseded(
            "EXTRACT_CANCELLED" if request_cancel else "EXTRACT_SUPERSEDED",
            "逐题识别已取消" if request_cancel else "逐题识别已由另一次执行接管",
            retryable=False,
        )

    return fake_stage


def stage_that_terminates_then_raises(factory, terminal, calls):
    """阶段在独立事务里先把 job 写成终态（带哨兵时间），再以 superseded 退出。"""

    def fake_stage(db, job_id):
        calls.append(str(job_id))
        with factory() as other:
            job = other.get(ImportJob, job_id)
            job.status = terminal
            job.finished_at = TERMINAL_SENTINEL
            job.cancel_requested = True
            other.commit()
        raise ImportStageSuperseded(
            "EXTRACT_SUPERSEDED", "逐题识别已由另一次执行接管", retryable=False
        )

    return fake_stage


def stage_that_returns_normally(factory, calls):
    """阶段执行中置 cancel 标记，但正常返回。"""

    def fake_stage(db, job_id):
        calls.append(str(job_id))
        set_cancel_requested(factory, job_id)

    return fake_stage


def read(factory, batch_id, job_id):
    with factory() as db:
        batch = db.get(ImportBatch, batch_id)
        items = list(
            db.scalars(
                select(ImportBatchItem)
                .where(ImportBatchItem.batch_id == batch_id)
                .order_by(ImportBatchItem.source_order)
            )
        )
        jobs = list(db.scalars(select(ImportJob).where(ImportJob.batch_id == batch_id)))
        return batch, items, jobs, db.get(ImportJob, job_id)


def cancel_audit_count(factory, job_id) -> int:
    with factory() as db:
        return db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.entity_id == job_id,
                AuditEvent.action == "import.cancelled",
            )
        )


def test_superseded_stage_with_cancel_request_finishes_cancellation(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    batch_id, job_id = seed_cancelled_batch(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        "extracting_questions",
        stage_that_raises(sync_factory, request_cancel=True, calls=calls),
    )

    run_wrapper(job_id)

    # 阶段确实执行了：本次覆盖的是「阶段中收到取消」而不是入口取消检查。
    assert calls == [str(job_id)]
    batch, items, jobs, job = read(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.cancelled
    assert job.finished_at is not None
    assert job.cancel_requested
    assert [item.status for item in items] == [
        ItemStatus.awaiting_review,
        ItemStatus.cancelled,
        ItemStatus.queued,
    ]
    assert batch.execution_status == Execution.cancelled
    assert len(jobs) == 2
    assert items[2].job_id is None
    assert dispatch_probe == []
    assert cancel_audit_count(sync_factory, job_id) == 1

    # 收尾发生在阶段租约仍然有效时，不需要等 2 小时租约过期。
    lease = datetime.fromisoformat(
        job.stage_states["extracting_questions"]["attempt_expires_at"]
    )
    assert lease > datetime.now(timezone.utc)

    with sync_factory() as db:
        # 已取消的 job 不会被全局对账重新派发。
        assert (
            parse_tasks.reconcile_import_jobs(db, minimum_age_seconds=0)["dispatched"]
            == 0
        )


def test_superseded_stage_without_cancel_request_keeps_state(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    batch_id, job_id = seed_cancelled_batch(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        "extracting_questions",
        stage_that_raises(sync_factory, request_cancel=False, calls=calls),
    )

    run_wrapper(job_id)

    assert calls == [str(job_id)]
    batch, items, jobs, job = read(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.running
    assert job.finished_at is None
    assert job.cancel_requested is False
    assert [item.status for item in items] == [
        ItemStatus.awaiting_review,
        ItemStatus.running,
        ItemStatus.queued,
    ]
    assert batch.execution_status == Execution.cancelled
    assert len(jobs) == 2
    assert dispatch_probe == []
    assert cancel_audit_count(sync_factory, job_id) == 0


@pytest.mark.parametrize(
    "terminal", [ImportJobStatus.succeeded, ImportJobStatus.cancelled]
)
def test_superseded_with_cancel_request_never_overwrites_terminal_job(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch, terminal
):
    batch_id, job_id = seed_cancelled_batch(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        "extracting_questions",
        stage_that_terminates_then_raises(sync_factory, terminal, calls),
    )

    run_wrapper(job_id)

    assert calls == [str(job_id)]
    batch, items, jobs, job = read(sync_factory, batch_id, job_id)
    assert job.status == terminal
    assert job.finished_at == TERMINAL_SENTINEL
    assert batch.execution_status == Execution.cancelled
    assert len(jobs) == 2
    assert dispatch_probe == []
    assert items[1].status == (
        ItemStatus.awaiting_review
        if terminal == ImportJobStatus.succeeded
        else ItemStatus.cancelled
    )
    # 已终态的任务不得再被取消收尾（不追加取消审计）。
    assert cancel_audit_count(sync_factory, job_id) == 0


def test_normal_stage_return_with_cancel_request_does_not_finalize_or_advance(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    batch_id, job_id = seed_cancelled_batch(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        "extracting_questions",
        stage_that_returns_normally(sync_factory, calls),
    )

    run_wrapper(job_id)

    assert calls == [str(job_id)]
    batch, items, jobs, job = read(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.cancelled
    assert job.finished_at is not None
    assert [item.status for item in items] == [
        ItemStatus.awaiting_review,
        ItemStatus.cancelled,
        ItemStatus.queued,
    ]
    assert batch.execution_status == Execution.cancelled
    assert len(jobs) == 2
    assert items[2].job_id is None
    assert dispatch_probe == []


def _seed_running_batch_for_unexpected_failure(factory):
    with factory() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload=dict(PIPELINE),
            discovery_status=ImportBatchDiscoveryStatus.completed,
            execution_status=Execution.running,
        )
        db.add(batch)
        db.flush()
        paper = Paper(paper_title="Paper 1", subject="math", source_provider="zjw")
        db.add(paper)
        db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs=dict(PIPELINE),
            stage_states={UNEXPECTED_STAGE: _lease_state()},
        )
        db.add(job)
        db.flush()
        db.add(
            ImportBatchItem(
                batch_id=batch.id,
                source_order=1,
                source_url="https://zujuan.xkw.com/gzsx/shijuan/1p1.html",
                paper_id=paper.id,
                status=ItemStatus.running,
                job_id=job.id,
            )
        )
        db.commit()
        return batch.id, job.id


def _stage_that_raises(error: Exception, calls: list[str], *, before=None):
    def fake_stage(db, job_id):
        calls.append(str(job_id))
        if before is not None:
            before(job_id)
        raise error

    return fake_stage


def _read_single_item_batch(factory, batch_id, job_id):
    with factory() as db:
        batch = db.get(ImportBatch, batch_id)
        item = db.scalar(
            select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
        )
        return batch, item, db.get(ImportJob, job_id)


def _unexpected_audit_count(factory, job_id) -> int:
    with factory() as db:
        return db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.entity_id == job_id,
                AuditEvent.action == "import.stage_unexpected_error",
            )
        )


def test_unexpected_stage_error_marks_job_failed_with_visible_reason(
    committed_case, sync_factory, dispatch_probe, monkeypatch
):
    """业务错误冒出阶段时：任务置 failed、原因可见、批次按失败暂停。"""
    del committed_case
    batch_id, job_id = _seed_running_batch_for_unexpected_failure(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        UNEXPECTED_STAGE,
        _stage_that_raises(
            BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效"), calls
        ),
    )

    run_wrapper(job_id)

    assert calls == [str(job_id)]
    batch, item, job = _read_single_item_batch(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.failed
    assert job.finished_at is not None
    assert job.error_code == UNEXPECTED_CODE
    assert job.error_detail["message"] == "精识别输入无效"
    assert job.current_stage == ImportJobStage.extracting_questions
    state = job.stage_states[UNEXPECTED_STAGE]
    assert state["status"] == "failed"
    assert state["error"] == {
        "code": UNEXPECTED_CODE,
        "message": "精识别输入无效",
        "retryable": False,
    }
    assert item.status == ItemStatus.failed
    assert item.error_code == UNEXPECTED_CODE
    assert batch.execution_status == Execution.paused
    assert batch.execution_error["error_code"] == UNEXPECTED_CODE
    assert _unexpected_audit_count(sync_factory, job_id) == 1
    assert dispatch_probe == []


def test_unexpected_stage_error_does_not_persist_internal_details(
    committed_case, sync_factory, dispatch_probe, monkeypatch
):
    """非业务异常只落类型名，不把上游地址或凭证写进任务状态。"""
    del committed_case
    _, job_id = _seed_running_batch_for_unexpected_failure(sync_factory)
    calls: list[str] = []
    secret = "https://upstream.internal/v1?api_key=secret-value"
    monkeypatch.setitem(
        dispatcher._RUNNERS, UNEXPECTED_STAGE, _stage_that_raises(RuntimeError(secret), calls)
    )

    run_wrapper(job_id)

    with sync_factory() as db:
        job = db.get(ImportJob, job_id)
        assert job.status == ImportJobStatus.failed
        assert job.error_detail["message"] == "RuntimeError: 导入阶段执行中断，未产出可交付结果"
        assert job.stage_states[UNEXPECTED_STAGE]["error"]["message"] == job.error_detail["message"]
        dumped = f"{job.error_detail}{job.stage_states}"
        assert secret not in dumped
        assert "secret-value" not in dumped
        assert "upstream.internal" not in dumped


def test_unexpected_stage_error_does_not_retry_forever(
    committed_case, sync_factory, dispatch_probe, monkeypatch
):
    """失败后再派发/再对账都不会重跑同一个阶段。"""
    del committed_case
    _, job_id = _seed_running_batch_for_unexpected_failure(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        UNEXPECTED_STAGE,
        _stage_that_raises(
            BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效"), calls
        ),
    )

    run_wrapper(job_id)
    run_wrapper(job_id)

    assert calls == [str(job_id)]
    with sync_factory() as db:
        assert (
            parse_tasks.reconcile_import_jobs(db, minimum_age_seconds=0)["dispatched"]
            == 0
        )


def test_unexpected_stage_error_keeps_cancel_semantics(
    committed_case, sync_factory, dispatch_probe, monkeypatch
):
    """阶段执行期间收到取消请求时仍按取消收尾，不把任务改写成失败。"""
    del committed_case
    batch_id, job_id = _seed_running_batch_for_unexpected_failure(sync_factory)

    def request_cancel(target):
        with sync_factory() as other:
            other.get(ImportJob, target).cancel_requested = True
            other.commit()

    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        UNEXPECTED_STAGE,
        _stage_that_raises(RuntimeError("boom"), calls, before=request_cancel),
    )

    run_wrapper(job_id)

    batch, item, job = _read_single_item_batch(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.cancelled
    assert job.error_code is None
    assert item.status == ItemStatus.cancelled
    assert _unexpected_audit_count(sync_factory, job_id) == 0


def test_unexpected_stage_error_stops_at_the_stage_that_failed(
    committed_case, sync_factory, dispatch_probe, monkeypatch
):
    """9e0e48fc 迟到 worker 防护：任务已推进到下一段后，旧段抛错不得把任务改写成失败。"""
    del committed_case
    batch_id, job_id = _seed_running_batch_for_unexpected_failure(sync_factory)

    def advance_then_fail(target):
        with sync_factory() as other:
            other.get(ImportJob, target).current_stage = ImportJobStage.embedding
            other.commit()

    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        UNEXPECTED_STAGE,
        _stage_that_raises(RuntimeError("boom"), calls, before=advance_then_fail),
    )

    run_wrapper(job_id)

    batch, item, job = _read_single_item_batch(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.running
    assert job.current_stage == ImportJobStage.embedding
    assert job.error_code is None
    assert "error" not in job.stage_states[UNEXPECTED_STAGE]
    assert item.status == ItemStatus.running
    assert batch.execution_status == Execution.running
    assert _unexpected_audit_count(sync_factory, job_id) == 0
