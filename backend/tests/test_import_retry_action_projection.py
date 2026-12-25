"""导入任务重试动作投影（retry_projections_for_jobs）及条目重试守卫测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import uuid

import pytest

from app.api.dependencies import Identity, UserRole
from app.models import (
    ImportBatchExecutionStatus,
    ImportBatchItemStatus,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
)
from sqlalchemy import not_, select
from sqlalchemy.dialects import postgresql

from app.services.imports import ai_review_recovery, batch_execution
from app.services.imports.control import retry_projections_for_jobs
from app.services.imports.queries import (
    _queued_batch_retry_clause,
    _queued_batch_retry_job_ids,
    _serialize,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION
from tests.test_import_batch_execution import skip_preflight
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.utils.errors import BusinessError, ErrorCode


class _ScalarsResult:
    def __init__(self, items):
        self._items = list(items)

    def all(self):
        return list(self._items)


class _ExecuteResult:
    def __init__(self, rows):
        self._rows = list(rows)

    def all(self):
        return list(self._rows)


class _FakeDb:
    def __init__(self, *, batches=(), items=()):
        self.batches = list(batches)
        self.items = list(items)
        self.scalar_queries = 0
        self.execute_queries = 0
        self.run_sync_calls = 0

    async def scalars(self, _statement):
        self.scalar_queries += 1
        return _ScalarsResult(self.batches)

    async def execute(self, _statement):
        self.execute_queries += 1
        return _ExecuteResult([
            (
                item.batch_id,
                item.job_id,
                item.status,
                item.id,
                item.updated_at,
                item.error_code,
                item.error_detail,
            )
            for item in self.items
        ])

    async def run_sync(self, callback):
        self.run_sync_calls += 1
        return callback(SimpleNamespace())


def _job(
    *,
    status: ImportJobStatus = ImportJobStatus.failed,
    job_type: ImportJobType = ImportJobType.initial_import,
    batch_id: uuid.UUID | None = None,
    stage: ImportJobStage | None = ImportJobStage.extracting_questions,
    stage_inputs: dict | None = None,
    stage_states: dict | None = None,
    paper_id: uuid.UUID | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        trace_id="trace-1",
        batch_id=batch_id,
        paper_id=paper_id or uuid.uuid4(),
        job_type=job_type,
        status=status,
        current_stage=stage,
        progress=Decimal("0.5"),
        error_code="ZJW_QUESTION_FAILED" if status is ImportJobStatus.failed else None,
        created_at=datetime.now(timezone.utc),
        started_at=datetime.now(timezone.utc),
        finished_at=datetime.now(timezone.utc),
        retry_count=0,
        cancel_requested=False,
        stage_inputs=stage_inputs if stage_inputs is not None else {"pipeline_version": PIPELINE_ZJW_QUESTION},
        stage_states=stage_states if stage_states is not None else {},
        stage_outputs={},
    )


def _paper(paper_id: uuid.UUID):
    return SimpleNamespace(id=paper_id, subject="math", paper_title="测试试卷", source_provider="zjw")


def _batch(
    *,
    creator_id: uuid.UUID,
    execution_status: ImportBatchExecutionStatus = ImportBatchExecutionStatus.paused,
    source: str = "zjw",
    input_payload: dict | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        trace_id="batch-trace-1",
        created_by=creator_id,
        source=source,
        execution_status=execution_status,
        input_payload=input_payload or {},
    )


def _item(
    *,
    batch_id: uuid.UUID,
    job_id: uuid.UUID | None,
    paper_id: uuid.UUID | None = None,
    status: ImportBatchItemStatus = ImportBatchItemStatus.failed,
    error_code: str | None = "ZJW_QUESTION_FAILED",
    error_detail: dict | None = None,
    updated_at: datetime | None = None,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        batch_id=batch_id,
        job_id=job_id,
        paper_id=paper_id or uuid.uuid4(),
        status=status,
        error_code=error_code,
        error_detail=error_detail,
        updated_at=updated_at or datetime(2026, 12, 14, 15, 51, 40, tzinfo=timezone.utc),
    )


@pytest.mark.asyncio
async def test_retry_projections_matrix_and_lockless_recovery(monkeypatch):
    creator_id = uuid.uuid4()
    other_user_id = uuid.uuid4()
    creator = Identity(user_id=creator_id, role=UserRole.user)
    other_user = Identity(user_id=other_user_id, role=UserRole.user)
    admin = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    # 1. 普通非清单失败任务 -> ('job', None)
    plain_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.idle, source="local_upload")
    plain_job = _job(
        batch_id=plain_batch.id,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION, "locate_protocol_version": "locate-v2"},
    )

    # 2. 批量清单 paused / completed / running 失败条目 -> ('batch_item', {...})
    paused_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.paused)
    paused_job = _job(batch_id=paused_batch.id)
    paused_ts = datetime(2026, 12, 14, 15, 31, 12, tzinfo=timezone.utc)
    paused_item = _item(
        batch_id=paused_batch.id,
        job_id=paused_job.id,
        error_code="ZJW_VISION_RESULT_UNKNOWN",
        error_detail={"message": "unknown", "retryable": False},
        updated_at=paused_ts,
    )
    superseded_job = _job(batch_id=paused_batch.id)

    completed_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.completed)
    completed_job = _job(batch_id=completed_batch.id)
    completed_item = _item(batch_id=completed_batch.id, job_id=completed_job.id)

    running_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.running)
    running_job = _job(batch_id=running_batch.id)
    running_item = _item(batch_id=running_batch.id, job_id=running_job.id)

    # 3. idle 与 cancelled 批次的失败条目 -> ('none', None)
    idle_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.idle)
    idle_job = _job(batch_id=idle_batch.id)
    idle_item = _item(batch_id=idle_batch.id, job_id=idle_job.id)

    cancelled_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.cancelled)
    cancelled_job = _job(batch_id=cancelled_batch.id)
    cancelled_item = _item(batch_id=cancelled_batch.id, job_id=cancelled_job.id)

    # 4. 批量清单 AI 审核恢复下游失败且仍为当前结果 -> ('job', None)，且查询阶段传 lock=False
    recovery_state = {
        "ai_review_recovery": {
            "operation_id": str(uuid.uuid4()),
            "status": "succeeded",
            "candidate_ids": [str(uuid.uuid4())],
        }
    }
    recovery_current_job = _job(
        batch_id=paused_batch.id,
        stage=ImportJobStage.embedding,
        stage_states=recovery_state,
    )
    recovery_stale_job = _job(
        batch_id=paused_batch.id,
        stage=ImportJobStage.routing,
        stage_states=recovery_state,
    )

    # 5. 非失败 / 解绑 / 仅审核恢复 / 管理员重处理 / 退役定位协议
    succeeded_job = _job(status=ImportJobStatus.succeeded, batch_id=plain_batch.id)
    detached_job = _job(batch_id=None)
    review_only_job = _job(
        batch_id=plain_batch.id,
        stage=ImportJobStage.routing,
        stage_states={"ai_review_recovery": {"mode": "current_model_review_only"}},
    )
    reprocess_job = _job(
        job_type=ImportJobType.reparse,
        batch_id=None,
        stage=ImportJobStage.routing,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
    )
    retired_locating_job = _job(
        batch_id=plain_batch.id,
        stage=ImportJobStage.locating_questions,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
    )

    seen_lock_flags: list[bool] = []

    def fake_assert_recovery_current_sync(_sync, target, allow_failed=False, lock=True):
        assert allow_failed is True
        seen_lock_flags.append(lock)
        if target.id == recovery_stale_job.id:
            raise ImportStageSuperseded("AI_REVIEW_RECOVERY_STALE", "stale", retryable=False)

    monkeypatch.setattr(ai_review_recovery, "assert_recovery_current_sync", fake_assert_recovery_current_sync)

    jobs = [
        plain_job,
        paused_job,
        superseded_job,
        completed_job,
        running_job,
        idle_job,
        cancelled_job,
        recovery_current_job,
        recovery_stale_job,
        succeeded_job,
        detached_job,
        review_only_job,
        reprocess_job,
        retired_locating_job,
    ]
    rows = [(job, _paper(job.paper_id)) for job in jobs]
    db = _FakeDb(
        batches=[plain_batch, paused_batch, completed_batch, running_batch, idle_batch, cancelled_batch],
        items=[paused_item, completed_item, running_item, idle_item, cancelled_item],
    )

    projections = await retry_projections_for_jobs(db, rows, identity=creator)
    assert projections[plain_job.id] == ("job", None)
    assert projections[paused_job.id] == (
        "batch_item",
        {
            "batch_id": paused_batch.id,
            "item_id": paused_item.id,
            "failure_at": paused_ts.isoformat(),
            "requires_confirmation": True,
            "resumes_batch": True,
        },
    )
    assert projections[completed_job.id] == (
        "batch_item",
        {
            "batch_id": completed_batch.id,
            "item_id": completed_item.id,
            "failure_at": completed_item.updated_at.isoformat(),
            "requires_confirmation": False,
            "resumes_batch": True,
        },
    )
    assert projections[running_job.id] == (
        "batch_item",
        {
            "batch_id": running_batch.id,
            "item_id": running_item.id,
            "failure_at": running_item.updated_at.isoformat(),
            "requires_confirmation": False,
            "resumes_batch": False,
        },
    )
    assert projections[superseded_job.id] == ("none", None)
    assert projections[idle_job.id] == ("none", None)
    assert projections[cancelled_job.id] == ("none", None)
    assert projections[recovery_current_job.id] == ("job", None)
    assert projections[recovery_stale_job.id] == ("none", None)
    assert projections[succeeded_job.id] == ("none", None)
    assert projections[detached_job.id] == ("none", None)
    assert projections[review_only_job.id] == ("none", None)
    assert projections[reprocess_job.id] == ("none", None)
    assert projections[retired_locating_job.id] == ("none", None)
    assert seen_lock_flags == [False, False]
    assert db.scalar_queries == 1
    assert db.execute_queries == 1

    # 非创建者普通用户对以上所有任务均无重试权限 -> 全部 ('none', None)
    other_projections = await retry_projections_for_jobs(db, rows, identity=other_user)
    assert all(value == ("none", None) for value in other_projections.values())

    # 管理员对重处理失败任务可重试 -> ('job', None)
    admin_projections = await retry_projections_for_jobs(
        db, [(reprocess_job, _paper(reprocess_job.paper_id))], identity=admin,
    )
    assert admin_projections[reprocess_job.id] == ("job", None)


@pytest.mark.asyncio
async def test_retry_projections_skips_queries_when_no_failed_jobs():
    db = _FakeDb()
    succeeded = _job(status=ImportJobStatus.succeeded, batch_id=uuid.uuid4())
    identity = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    projections = await retry_projections_for_jobs(db, [(succeeded, _paper(succeeded.paper_id))], identity=identity)
    assert projections == {succeeded.id: ("none", None)}
    assert db.scalar_queries == 0
    assert db.execute_queries == 0


class _RetryBatchItemDb:
    def __init__(self, *, batch, item, paper=None, previous=None):
        self.batch = batch
        self.item = item
        self.paper = paper
        self.previous = previous
        self.scalars_calls = 0

    async def scalar(self, _statement):
        self.scalars_calls += 1
        if self.scalars_calls == 1:
            return self.batch.id
        if self.scalars_calls == 2:
            return self.batch
        if self.scalars_calls == 3:
            return self.item
        return self.previous

    async def get(self, _model, _pk, **_kwargs):
        return self.paper

    async def run_sync(self, callback):
        return callback(SimpleNamespace())


@pytest.mark.asyncio
async def test_retry_batch_item_rejects_idle_stale_job_and_ai_recovery(monkeypatch):
    creator_id = uuid.uuid4()
    identity = Identity(user_id=creator_id, role=UserRole.user)
    monkeypatch.setattr(batch_execution, "restore_import_trace", lambda _sync, record: record.trace_id)
    skip_preflight(monkeypatch)

    # 1. idle 批次禁止重试条目
    idle_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.idle)
    idle_item = _item(batch_id=idle_batch.id, job_id=uuid.uuid4())
    with pytest.raises(BusinessError) as idle_exc:
        await batch_execution.retry_batch_item(
            _RetryBatchItemDb(batch=idle_batch, item=idle_item),
            item_id=idle_item.id,
            identity=identity,
        )
    assert idle_exc.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert "尚未开始" in idle_exc.value.message

    # 2. expected_job_id 与当前条目关联任务不一致 -> 拒绝旧页面重试
    paused_batch = _batch(creator_id=creator_id, execution_status=ImportBatchExecutionStatus.paused)
    current_job_id = uuid.uuid4()
    paused_item = _item(batch_id=paused_batch.id, job_id=current_job_id)
    with pytest.raises(BusinessError) as stale_exc:
        await batch_execution.retry_batch_item(
            _RetryBatchItemDb(batch=paused_batch, item=paused_item),
            item_id=paused_item.id,
            identity=identity,
            expected_job_id=uuid.uuid4(),
        )
    assert stale_exc.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert "原任务关联已变化" in stale_exc.value.message

    # 3. 存在未完成 AI 审核恢复标记时，清单入口禁止接管，避免与原任务续跑竞争
    paper_id = uuid.uuid4()
    recovery_job = _job(
        batch_id=paused_batch.id,
        paper_id=paper_id,
        stage=ImportJobStage.routing,
        stage_states={
            "ai_review_recovery": {
                "operation_id": str(uuid.uuid4()),
                "status": "succeeded",
                "candidate_ids": [str(uuid.uuid4())],
            }
        },
    )
    recovery_item = _item(batch_id=paused_batch.id, job_id=recovery_job.id, paper_id=paper_id)
    monkeypatch.setattr(batch_execution, "item_execution_payload", lambda _payload, _item_id: {"pipeline_version": PIPELINE_ZJW_QUESTION})
    monkeypatch.setattr(batch_execution, "_batch_execution_error", lambda _payload: None)
    monkeypatch.setattr(batch_execution, "zjw_paper_blocks_admission", lambda _session, _paper_id, **_kwargs: False)

    with pytest.raises(BusinessError) as recovery_exc:
        await batch_execution.retry_batch_item(
            _RetryBatchItemDb(
                batch=paused_batch,
                item=recovery_item,
                paper=_paper(paper_id),
                previous=recovery_job,
            ),
            item_id=recovery_item.id,
            identity=identity,
            expected_job_id=recovery_job.id,
        )
    assert recovery_exc.value.code is ErrorCode.TASK_NOT_RETRYABLE
    assert recovery_exc.value.message == "AI review recovery must resume on the original job"


def test_serialize_includes_retry_action_and_target():
    job = _job(batch_id=uuid.uuid4())
    target = {
        "batch_id": job.batch_id,
        "item_id": uuid.uuid4(),
        "failure_at": "2026-12-14T15:51:40+00:00",
        "requires_confirmation": False,
        "resumes_batch": True,
    }
    payload = _serialize(job, _paper(job.paper_id), retry_action="batch_item", retry_target=target)
    assert payload["retry_action"] == "batch_item"
    assert payload["retry_target"] == target
    assert payload["batch_retry_queued"] is False

    queued_payload = _serialize(job, _paper(job.paper_id), batch_retry_queued=True)
    assert queued_payload["batch_retry_queued"] is True


class _QueuedItemsDb:
    def __init__(self, rows=()):
        self._rows = list(rows)
        self.execute_calls = 0
        self.last_statement = None

    async def execute(self, statement):
        self.execute_calls += 1
        self.last_statement = statement
        return _ExecuteResult(self._rows)


@pytest.mark.asyncio
async def test_queued_batch_retry_job_ids_skips_db_when_no_batch_failed_candidates():
    db = _QueuedItemsDb()
    running_job = _job(status=ImportJobStatus.running, batch_id=uuid.uuid4())
    local_failed = _job(status=ImportJobStatus.failed, batch_id=None)

    matched = await _queued_batch_retry_job_ids(
        db,
        [(running_job, _paper(running_job.paper_id)), (local_failed, _paper(local_failed.paper_id))],
    )

    assert matched == set()
    assert db.execute_calls == 0


@pytest.mark.asyncio
async def test_queued_batch_retry_job_ids_matches_job_id_or_unlinked_paper_id():
    batch_id = uuid.uuid4()
    other_batch_id = uuid.uuid4()
    linked_job = _job(status=ImportJobStatus.failed, batch_id=batch_id)
    unlinked_job = _job(status=ImportJobStatus.failed, batch_id=batch_id)
    stale_other_job = _job(status=ImportJobStatus.failed, batch_id=other_batch_id)

    db = _QueuedItemsDb(
        rows=[
            (batch_id, linked_job.id, linked_job.paper_id),
            (batch_id, None, unlinked_job.paper_id),
            (other_batch_id, uuid.uuid4(), stale_other_job.paper_id),
        ]
    )
    matched = await _queued_batch_retry_job_ids(
        db,
        [
            (linked_job, _paper(linked_job.paper_id)),
            (unlinked_job, _paper(unlinked_job.paper_id)),
            (stale_other_job, _paper(stale_other_job.paper_id)),
        ],
    )

    assert matched == {linked_job.id, unlinked_job.id}
    assert db.execute_calls == 1
    sql = str(db.last_statement.compile(dialect=postgresql.dialect()))
    assert "execution_status" in sql
    assert "import_batch_items.status" in sql


def test_queued_batch_retry_clause_uses_correlated_exists_without_outer_batch():
    clause = not_(_queued_batch_retry_clause())
    sql = str(select(clause).compile(dialect=postgresql.dialect()))
    assert "EXISTS" in sql
    assert "import_batches.execution_status" in sql
    assert "import_batch_items.job_id IS NULL" in sql
