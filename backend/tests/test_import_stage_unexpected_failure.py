"""阶段抛出未归类异常时，调度器必须落成可见失败，不能停在 running 被无限重投。

真实缺陷：整卷复用识别的第一步 `bundle_input_fingerprint` 抛 `BusinessError`
（冻结的 request_parameters 里带 `thinking_levels` 列表），而 `run_import_job`
只捕获 `ImportStageSuperseded`：异常直接冒出 Celery，任务既没失败也没推进；阶段租约
到期后 `reconcile_import_jobs` 再派发，同一个异常每约 11 分钟重复一次，界面始终显示
"处理中"，用户看不到任何原因。

本文件直接调用真实 `run_import_job` 与 `parse_tasks.dispatch_import_job`，只把阶段
执行体换成会抛未归类异常的替身。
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
from app.tasks import batch_tasks, parse_tasks
from app.tasks.import_pipeline import dispatcher
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

STAGE = "extracting_questions"
PIPELINE = {"pipeline_version": "zjw-question-llm-v1"}
UNEXPECTED_CODE = "IMPORT_STAGE_UNEXPECTED"


@pytest.fixture
def sync_factory():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def dispatch_probe(monkeypatch, sync_factory):
    """把 parse_tasks 的包装器接到测试库，并记录任何派发。"""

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


def _lease_state() -> dict:
    return {
        "status": "running",
        "attempt_token": str(uuid.uuid4()),
        "attempt_expires_at": (
            datetime.now(timezone.utc) + timedelta(hours=2)
        ).isoformat(),
    }


def seed_running_batch(factory):
    """一个正在串行执行的组卷网批次：唯一任务停在逐题识别阶段。"""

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
            stage_states={STAGE: _lease_state()},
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


def run_wrapper(job_id):
    parse_tasks.dispatch_import_job(str(job_id))


def stage_that_raises(error: Exception, calls: list[str], *, before=None):
    """阶段执行体：可选先做一次独立事务里的状态改动，再抛未归类异常。"""

    def fake_stage(db, job_id):
        calls.append(str(job_id))
        if before is not None:
            before(job_id)
        raise error

    return fake_stage


def read(factory, batch_id, job_id):
    with factory() as db:
        batch = db.get(ImportBatch, batch_id)
        item = db.scalar(
            select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
        )
        return batch, item, db.get(ImportJob, job_id)


def unexpected_audit_count(factory, job_id) -> int:
    with factory() as db:
        return db.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.entity_id == job_id,
                AuditEvent.action == "import.stage_unexpected_error",
            )
        )


def test_unexpected_stage_error_marks_job_failed_with_visible_reason(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    """业务错误冒出阶段时：任务置 failed、原因可见、批次按失败暂停。"""

    batch_id, job_id = seed_running_batch(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        STAGE,
        stage_that_raises(
            BusinessError(ErrorCode.VALIDATION_ERROR, "精识别输入无效"), calls
        ),
    )

    # 异常不得冒出调度器：冒出即等于任务停在 running，等下一次对账重投。
    run_wrapper(job_id)

    assert calls == [str(job_id)]
    batch, item, job = read(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.failed
    assert job.finished_at is not None
    assert job.error_code == UNEXPECTED_CODE
    assert job.error_detail["message"] == "精识别输入无效"
    assert job.current_stage == ImportJobStage.extracting_questions
    state = job.stage_states[STAGE]
    assert state["status"] == "failed"
    assert state["error"] == {
        "code": UNEXPECTED_CODE,
        "message": "精识别输入无效",
        "retryable": False,
    }
    # 批次串行语义：当前条目失败即暂停整批，不自动推进下一份。
    assert item.status == ItemStatus.failed
    assert item.error_code == UNEXPECTED_CODE
    assert batch.execution_status == Execution.paused
    assert batch.execution_error["error_code"] == UNEXPECTED_CODE
    assert unexpected_audit_count(sync_factory, job_id) == 1
    assert dispatch_probe == []


def test_unexpected_stage_error_does_not_persist_internal_details(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    """非业务异常只落类型名，不把上游地址或凭证写进任务状态。"""

    _, job_id = seed_running_batch(sync_factory)
    calls: list[str] = []
    secret = "https://upstream.internal/v1?api_key=secret-value"
    monkeypatch.setitem(
        dispatcher._RUNNERS, STAGE, stage_that_raises(RuntimeError(secret), calls)
    )

    run_wrapper(job_id)

    with sync_factory() as db:
        job = db.get(ImportJob, job_id)
        assert job.status == ImportJobStatus.failed
        assert job.error_detail["message"] == "RuntimeError: 导入阶段执行中断，未产出可交付结果"
        assert job.stage_states[STAGE]["error"]["message"] == job.error_detail["message"]
        dumped = f"{job.error_detail}{job.stage_states}"
        assert secret not in dumped
        assert "secret-value" not in dumped
        assert "upstream.internal" not in dumped


def test_unexpected_stage_error_does_not_retry_forever(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    """失败后再派发/再对账都不会重跑同一个阶段：不再每 11 分钟重复同一个异常。"""

    _, job_id = seed_running_batch(sync_factory)
    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        STAGE,
        stage_that_raises(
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
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    """阶段执行期间收到取消请求时仍按取消收尾，不把任务改写成失败。"""

    batch_id, job_id = seed_running_batch(sync_factory)

    def request_cancel(target):
        with sync_factory() as other:
            other.get(ImportJob, target).cancel_requested = True
            other.commit()

    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        STAGE,
        stage_that_raises(RuntimeError("boom"), calls, before=request_cancel),
    )

    run_wrapper(job_id)

    batch, item, job = read(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.cancelled
    assert job.error_code is None
    assert item.status == ItemStatus.cancelled
    assert unexpected_audit_count(sync_factory, job_id) == 0


def test_unexpected_stage_error_stops_at_the_stage_that_failed(
    clean_business_tables, sync_factory, dispatch_probe, monkeypatch
):
    """9e0e48fc 迟到 worker 防护：任务已推进到下一段后，旧段抛错不得把任务改写成失败。"""

    batch_id, job_id = seed_running_batch(sync_factory)

    def advance_then_fail(target):
        with sync_factory() as other:
            other.get(ImportJob, target).current_stage = ImportJobStage.embedding
            other.commit()

    calls: list[str] = []
    monkeypatch.setitem(
        dispatcher._RUNNERS,
        STAGE,
        stage_that_raises(RuntimeError("boom"), calls, before=advance_then_fail),
    )

    run_wrapper(job_id)

    batch, item, job = read(sync_factory, batch_id, job_id)
    assert job.status == ImportJobStatus.running
    assert job.current_stage == ImportJobStage.embedding
    assert job.error_code is None
    assert "error" not in job.stage_states[STAGE]
    assert item.status == ItemStatus.running
    assert batch.execution_status == Execution.running
    assert unexpected_audit_count(sync_factory, job_id) == 0
