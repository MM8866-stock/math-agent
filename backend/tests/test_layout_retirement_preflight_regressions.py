"""定位退役审查回归：执行快照缺项失败关闭，批次控制在写入前拒绝。"""

from copy import deepcopy
from types import SimpleNamespace
import uuid

import pytest

from app.api.dependencies import Identity, UserRole
from app.models import ImportBatch
from app.services.imports import batch_execution
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    locating_execution_error,
    locating_pending_error,
)
from app.utils.errors import BusinessError


@pytest.fixture(autouse=True)
def _no_preflight(monkeypatch):
    """这些用例验证串行准入与恢复语义，开跑前检查（登录、来源）另由 test_batch_preflight 覆盖。"""

    async def passed(*_args, **_kwargs):
        return []

    monkeypatch.setattr("app.services.imports.batch_execution.run_preflight", passed)


def incomplete_inputs(explicit_null):
    inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    if explicit_null:
        inputs["layout_config"] = None
    return inputs


@pytest.mark.parametrize("explicit_null", [False, True])
def test_missing_layout_config_is_not_an_executable_v4_snapshot(explicit_null):
    inputs = incomplete_inputs(explicit_null)
    before = deepcopy(inputs)
    assert locating_execution_error(inputs)
    assert inputs == before


@pytest.mark.parametrize("explicit_null", [False, True])
@pytest.mark.parametrize("stage", [None, "preparing_pdf", "mineru", "locating_questions"])
def test_missing_layout_is_rejected_before_any_locating_prerequisite(explicit_null, stage):
    inputs = incomplete_inputs(explicit_null)
    before = deepcopy(inputs)
    assert locating_pending_error(inputs, stage)
    assert inputs == before


@pytest.mark.parametrize("explicit_null", [False, True])
@pytest.mark.parametrize("stage", ["awaiting_region_review", "extracting_questions", "embedding", "routing"])
def test_completed_locating_downstream_does_not_require_a_new_layout_snapshot(explicit_null, stage):
    inputs = incomplete_inputs(explicit_null)
    assert locating_pending_error(inputs, stage) is None


def test_complete_current_v4_layout_remains_executable():
    inputs = {"pipeline_version": PIPELINE_MINERU_REGION, "layout_config": mineru_layout_config()}
    assert locating_execution_error(inputs) is None


class BatchControlSession:
    """只替代持久化边界，真实批次授权、状态与退役判定仍由被测服务执行。"""

    def __init__(self, batch, pending):
        self.batch = batch
        self.pending = pending
        self.writes = []
        self.audit_calls = []

    async def scalar(self, statement):
        assert statement.column_descriptions[0]["entity"] is ImportBatch
        return self.batch

    async def scalars(self, statement):
        values = statement.compile().params.values()
        assert any(
            isinstance(value, (list, tuple))
            and set(value) == {batch_execution.ItemStatus.discovered, batch_execution.ItemStatus.queued}
            for value in values
        )
        return [uuid.uuid4()] if self.pending else []

    async def run_sync(self, fn):
        return fn(self)

    async def execute(self, statement):
        self.writes.append(statement)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["start", "resume"])
@pytest.mark.parametrize("pipeline", [PIPELINE_REGION, PIPELINE_MINERU_REGION])
async def test_retired_batch_with_pending_new_jobs_rejects_before_writes(monkeypatch, operation, pipeline):
    inputs = {"pipeline_version": pipeline}
    if pipeline == PIPELINE_MINERU_REGION:
        inputs["layout_config"] = {**mineru_layout_config(), "label_schema_version": "question-block-labels-v3"}
    batch = SimpleNamespace(
        id=uuid.uuid4(), source="zjw", created_by=uuid.uuid4(), input_payload=inputs,
        discovery_status=batch_execution.ImportBatchDiscoveryStatus.completed,
        execution_status=batch_execution.Execution.idle if operation == "start" else batch_execution.Execution.paused,
        trace_id=uuid.uuid4().hex,
    )
    db = BatchControlSession(batch, pending=True)
    identity = Identity(user_id=batch.created_by, role=UserRole.admin)

    async def record_audit(db, batch, identity, action, item=None):
        db.audit_calls.append(action)

    monkeypatch.setattr(batch_execution, "_audit", record_audit)
    call = batch_execution.start_batch_execution if operation == "start" else batch_execution.resume_batch_execution
    before = deepcopy(vars(batch))
    with pytest.raises(BusinessError, match="退役"):
        await call(db, batch_id=batch.id, identity=identity)
    assert vars(batch) == before
    assert db.writes == []
    assert db.audit_calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["start", "resume"])
async def test_retired_batch_without_new_jobs_can_continue_existing_downstream(monkeypatch, operation):
    batch = SimpleNamespace(
        id=uuid.uuid4(), source="zjw", created_by=uuid.uuid4(),
        input_payload={"pipeline_version": PIPELINE_REGION},
        discovery_status=batch_execution.ImportBatchDiscoveryStatus.completed,
        execution_status=batch_execution.Execution.idle if operation == "start" else batch_execution.Execution.paused,
        trace_id=uuid.uuid4().hex,
    )
    db = BatchControlSession(batch, pending=False)
    identity = Identity(user_id=batch.created_by, role=UserRole.admin)

    async def record_audit(db, batch, identity, action, item=None):
        db.audit_calls.append(action)

    monkeypatch.setattr(batch_execution, "_audit", record_audit)
    call = batch_execution.start_batch_execution if operation == "start" else batch_execution.resume_batch_execution
    assert await call(db, batch_id=batch.id, identity=identity) is batch
    assert db.writes
    assert len(db.audit_calls) == 1
