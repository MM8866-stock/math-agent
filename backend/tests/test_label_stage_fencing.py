"""新定位阶段的真实数据库租约与调用预算回归。"""

from __future__ import annotations

import asyncio
import uuid

import pytest

from app.models import ImportBatch, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper
from app.services.imports.control import retry_job
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.stages import layout
from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.utils.errors import BusinessError, ErrorCode
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal, USER_ID
from tests.mineru_region_fixtures import ADMIN


@pytest.fixture
def sessions(committed_case):
    """提供连接测试库的同步 sessionmaker，供各用例独立开会话验证租约与预算并在用例后清理。"""
    return conftest._get_sync_session_factory()


def _new_job(db, *, layout_config=None):
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="定位租约回归", source_provider="local_upload", content_hash=uuid.uuid4().hex)
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.locating_questions,
        stage_inputs={
            "pipeline_version": "mineru-region-v1",
            "layout_config": mineru_layout_config() if layout_config is None else layout_config,
        },
        stage_states={},
        stage_outputs={},
    )
    db.add(job)
    db.commit()
    return job


def _frozen_v3_layout_config() -> dict:
    """历史 `question-block-labels-v3` 冻结快照：产品已删除该模板，按历史字段构造字面量。"""
    return {**mineru_layout_config(), "label_schema_version": "question-block-labels-v3"}


def test_mineru_job_without_a_frozen_layout_config_fails_closed_without_a_lease(sessions):
    """没有冻结布局配置的 MinerU 任务：领取时失败关闭，不静默冻结新协议、不领租约、不发请求。"""
    with sessions() as db:
        job = _new_job(db)
        job.stage_inputs = {"pipeline_version": "mineru-region-v1"}
        db.commit()
        assert layout._claim(db, job.id) is None
        db.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LAYOUT_VERSION"
        assert job.stage_inputs == {"pipeline_version": "mineru-region-v1"}
        state = job.stage_states["locating_questions"]
        assert state["status"] == "failed"
        assert "attempt_token" not in state and "label_attempts" not in state


def test_frozen_v3_job_is_rejected_before_retry_and_never_gets_a_lease(sessions):
    """旧 v3 冻结快照：普通重试在排队前拒绝，定位领取失败关闭且不刷新协议、不清预算。"""
    with sessions() as db:
        frozen = _new_job(db, layout_config=_frozen_v3_layout_config())
        frozen.status = ImportJobStatus.failed
        db.commit()
        before = frozen.stage_inputs["layout_config"]

        async def retry():
            async with TestSessionLocal() as async_db:
                with pytest.raises(BusinessError) as caught:
                    await retry_job(async_db, job_id=frozen.id, identity=ADMIN)
                assert caught.value.code is ErrorCode.TASK_NOT_RETRYABLE

        asyncio.run(retry())
        db.refresh(frozen)
        assert frozen.stage_inputs["layout_config"] == before
        assert frozen.stage_states == {}
        # 即使绕过重试入口直接派发，定位领取也失败关闭：不计尝试、不领租约、不发请求。
        assert layout._claim(db, frozen.id) is None
        db.refresh(frozen)
        assert frozen.status is ImportJobStatus.failed
        assert frozen.error_code == "REGION_LAYOUT_VERSION"
        assert frozen.stage_states["locating_questions"]["status"] == "failed"
        assert "attempt_token" not in frozen.stage_states["locating_questions"]
        assert "label_attempts" not in frozen.stage_states["locating_questions"]


def test_live_label_lease_cannot_be_claimed_twice(sessions):
    """确认活跃定位租约只能领取一次，重复领取返回 None 且不覆盖 token。"""
    with sessions() as db:
        job = _new_job(db)
        first = layout._claim(db, job.id)
        duplicate = layout._claim(db, job.id)
        assert first is not None
        assert duplicate is None
        db.refresh(job)
        assert job.stage_states["locating_questions"]["attempt_token"] == first["token"]


def test_label_claim_refreshes_a_previously_loaded_job(sessions):
    """确认领取租约以数据库最新状态为准，陈旧会话不会重复领取。"""
    with sessions() as stale:
        job = _new_job(stale)
        with sessions() as other:
            current = layout._claim(other, job.id)
        assert job.stage_states == {}
        assert layout._claim(stale, job.id) is None
        stale.refresh(job)
        assert job.stage_states["locating_questions"]["attempt_token"] == current["token"]


def test_label_retry_resets_per_execution_calls_and_counts_attempts(sessions):
    """LABEL_CONTRACT_SOURCE_COMPLETE 下已有预占拒绝自动重发；未预占的失败才允许领取新租约。"""
    with sessions() as db:
        job = _new_job(db)
        job.status = ImportJobStatus.failed
        job.stage_states = {"locating_questions": {"status": "failed", "external_calls": 2}}
        db.commit()
        assert layout._claim(db, job.id) is None
        db.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LAYOUT_DELIVERY_UNKNOWN"
        state = job.stage_states["locating_questions"]
        assert state["status"] == "failed"
        assert state["error"]["code"] == "REGION_LAYOUT_DELIVERY_UNKNOWN"
        assert state["external_calls"] == 2
        assert "label_attempts" not in state

        # 上次失败前尚未发出外部请求（external_calls=0）时，重试可安全领取租约并计数。
        clean_job = _new_job(db)
        clean_job.status = ImportJobStatus.failed
        clean_job.stage_states = {"locating_questions": {"status": "failed", "external_calls": 0}}
        db.commit()
        attempt = layout._claim(db, clean_job.id)
        assert attempt is not None and attempt["external_calls"] == 0
        db.refresh(clean_job)
        clean_state = clean_job.stage_states["locating_questions"]
        assert clean_state["external_calls"] == 0
        assert clean_state["label_attempts"] == 1


def test_label_call_budget_is_saved_before_external_work(sessions):
    """确认发起外部调用前先持久化调用次数与 attempt token。"""
    with sessions() as worker:
        job = _new_job(worker)
        attempt = layout._claim(worker, job.id)

        async def provider():
            with sessions() as observer:
                state = observer.get(ImportJob, job.id).stage_states["locating_questions"]
                assert state["external_calls"] == 1
                assert state["attempt_token"] == attempt["token"]
            raise RuntimeError("simulated provider failure")

        with pytest.raises(ImportStageError) as caught:
            layout._call(attempt, provider, db=worker)
        assert caught.value.code == "REGION_LAYOUT_DELIVERY_UNKNOWN"
        assert not caught.value.retryable
        assert isinstance(caught.value.__cause__, RuntimeError)
        assert "simulated provider failure" in str(caught.value.__cause__)
        with sessions() as observer:
            assert observer.get(ImportJob, job.id).stage_states["locating_questions"]["external_calls"] == 1


def test_cancelled_label_attempt_cannot_start_an_external_call(sessions):
    """确认已取消的任务不能开始外部调用，抛 ImportStageSuperseded 且不改变取消状态。"""
    with sessions() as worker:
        job = _new_job(worker)
        attempt = layout._claim(worker, job.id)
        with sessions() as cancelling:
            current = cancelling.get(ImportJob, job.id)
            current.cancel_requested = True
            current.status = ImportJobStatus.cancelled
            cancelling.commit()
        invoked = False

        async def provider():
            nonlocal invoked
            invoked = True
            return {}

        with pytest.raises(ImportStageSuperseded):
            layout._call(attempt, provider, db=worker)
        assert not invoked
        with sessions() as observer:
            current = observer.get(ImportJob, job.id)
            assert current.cancel_requested
            assert current.status is ImportJobStatus.cancelled


def test_exhausted_per_execution_budget_never_calls_provider(sessions):
    """确认单次执行调用预算耗尽时抛 REGION_LAYOUT_BUDGET（不可重试）且不调用提供方。"""
    with sessions() as worker:
        job = _new_job(worker)
        attempt = layout._claim(worker, job.id)
        for _ in range(layout._attempt_budget(attempt)):
            layout._reserve_label_call(worker, attempt)
        invoked = False

        async def provider():
            nonlocal invoked
            invoked = True
            return {}

        with pytest.raises(ImportStageError) as caught:
            layout._call(attempt, provider, db=worker)
        assert caught.value.code == "REGION_LAYOUT_BUDGET"
        assert not caught.value.retryable
        assert not invoked


def test_label_claim_stops_after_the_execution_cap(sessions):
    """确认定位执行领取达到上限后不再发放租约，并记录需显式重新处理。"""
    with sessions() as db:
        job = _new_job(db)
        job.status = ImportJobStatus.failed
        job.stage_states = {"locating_questions": {"status": "failed", "label_attempts": layout._MAX_LABEL_ATTEMPTS}}
        db.commit()
        assert layout._claim(db, job.id) is None
        db.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LAYOUT_BUDGET"


@pytest.mark.parametrize("provider_fails", [False, True], ids=["success-response", "error-response"])
def test_late_label_response_cannot_overwrite_cancellation(sessions, provider_fails):
    """确认迟到的成功或失败结果都不能覆盖取消状态，任务保持 cancelled 且无错误码。"""
    with sessions() as worker:
        job = _new_job(worker)
        attempt = layout._claim(worker, job.id)

        async def provider():
            with sessions() as cancelling:
                current = cancelling.get(ImportJob, job.id)
                current.cancel_requested = True
                current.status = ImportJobStatus.cancelled
                cancelling.commit()
            if provider_fails:
                raise ImportStageError("PROVIDER_FAILED", "simulated late error")
            return {"late": "response"}

        try:
            layout._call(attempt, provider, db=worker)
        except ImportStageError as exc:
            if not isinstance(exc, ImportStageSuperseded):
                layout._fail(worker, attempt, exc)
        else:
            pytest.fail("已取消任务的迟到结果被接受")
        with sessions() as observer:
            current = observer.get(ImportJob, job.id)
            assert current.cancel_requested
            assert current.status is ImportJobStatus.cancelled
            assert current.error_code is None
            assert current.stage_states["locating_questions"]["external_calls"] == 1
