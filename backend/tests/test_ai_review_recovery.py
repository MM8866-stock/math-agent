"""显式技术失败重审的独立验收：准入、计数、幂等、并发与冻结输入保护。

按本轮已确认合同编写：
- ``POST /api/v1/imports/{job_id}/ai-review/retry``，body ``{operation_id: UUID}``，
  202 返回 ImportJobDto；管理员或初次导入创建者准入，无权者不可调用且计数为 0。
- 只选择当前有效、未被人工触碰/批准/替代/已发布、``ai_review.status=failed`` 且
  **全部**问题码属于技术失败集合的候选；语义/素材/配置/身份失败不选。
- 仅终态且现行任务可选；cancelled、结果已删除、被更新任务替代、审核已定稿一律拒绝。
- ``stage_inputs`` 逐字节不变、原绑定与 config hash 不变；本轮预算独立为 5/10。
- 同一 operation 重复提交（含响应丢失重提）不增加调用、不重置预算；历史 operation
  永久幂等；不同 operation 并发只接纳一个。
- 重审后基础设施失败时，普通重试续原 job 原 operation，不刷新预算。

``_confirmed_candidates`` 会真实执行 MinerU/定位/识别同步阶段，不能在事件循环里跑，
因此需要准备数据的异步用例统一用 ``_prepare`` 在线程中建库。
"""

from __future__ import annotations

import asyncio
from datetime import timedelta
import json
import threading
import time
import uuid

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.services.imports.ai_review import run_ai_review
from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.ai_review_recovery import (
    RECOVERY_STATE,
    ai_review_retryable_counts,
    retry_ai_review,
)
from app.services.imports.control import retry_job
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal
from tests.mineru_region_fixtures import ADMIN
from tests.test_ai_review_engine import (  # noqa: F401 — sessions 是 pytest fixture
    _confirmed_candidates,
    _review_response,
    _seed_review_binding,
    sessions,
)

RETRY_URL = "/api/v1/imports/{job_id}/ai-review/retry"


# ------------------------------------------------------------------ 数据准备


def _fail_review(session, job_id, *, technical=True):
    """跑一次真实审核并注入技术失败（或合法 needs_review）。"""

    def reviewer(request):
        if technical:
            raise OSError("injected transport failure")
        return _review_response(request, source_answer="present", generated_answer=None)

    run_ai_review(session, job_id, reviewer=reviewer)
    session.expire_all()


def _mark_embedding_failed(session, job_id, *, code="EMBEDDING_FAILED"):
    """把任务落成「审核已出技术失败、随后向量阶段基础设施失败」的真实状态。"""

    job = session.get(ImportJob, job_id, populate_existing=True)
    states = dict(job.stage_states or {})
    states["embedding"] = {
        "status": "failed", "finished_at": "2026-10-15T00:00:00+00:00",
        "error": {"code": code, "message": "题目向量生成失败", "retryable": True},
    }
    job.stage_states = states
    job.status = ImportJobStatus.failed
    job.current_stage = ImportJobStage.embedding
    job.error_code = code
    job.error_detail = {"message": "题目向量生成失败", "retryable": True}
    session.commit()


def _build_recoverable(session, tmp_path, monkeypatch, *, technical=True):
    """建立「技术失败待重审」的真实任务，返回 (job_id, 候选行, 冻结快照)。

    真实任务在进入向量阶段时会冻结 ``embedding_binding_snapshot``；显式重审要求
    该冻结值继续有效（不重新冻结），因此这里按生产路径先冻结一次。
    """

    from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot_sync

    seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
    snapshot = _seed_review_binding(session, session.get(ImportJob, job_id))
    _fail_review(session, job_id, technical=technical)
    job = session.get(ImportJob, job_id, populate_existing=True)
    inputs = dict(job.stage_inputs or {})
    if not inputs.get("embedding_binding_snapshot"):
        inputs["embedding_binding_snapshot"] = freeze_embedding_binding_snapshot_sync(session)
        job.stage_inputs = inputs
        session.commit()
    _mark_embedding_failed(session, job_id)
    return job_id, candidates, snapshot


async def _prepare(tmp_path, monkeypatch, *, technical=True):
    """在线程里用自己的同步会话准备数据；返回可跨会话使用的纯值。"""

    def build():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as session:
                job_id, candidates, snapshot = _build_recoverable(
                    session, tmp_path, monkeypatch, technical=technical
                )
                job = session.get(ImportJob, job_id)
                return {
                    "job_id": job_id,
                    "paper_id": job.paper_id,
                    "candidate_ids": [row.id for row in candidates],
                    "snapshot": snapshot,
                }
        finally:
            engine.dispose()

    return await asyncio.to_thread(build)


async def _counts(job_id, *, identity=ADMIN):
    """在独立异步会话里按真实候选条件计数。"""

    async with TestSessionLocal() as db:
        job = await db.get(ImportJob, job_id)
        paper = await db.get(Paper, job.paper_id)
        return await ai_review_retryable_counts(db, [(job, paper)], identity=identity)


async def _submit(job_id, operation, *, identity=ADMIN):
    async with TestSessionLocal() as db:
        return await retry_ai_review(db, job_id=job_id, operation_id=operation, identity=identity)


def _marker(session, job_id) -> dict:
    job = session.get(ImportJob, job_id, populate_existing=True)
    return dict((job.stage_states or {}).get(RECOVERY_STATE) or {})


# ------------------------------------------------------------------ 准入与计数


def test_retryable_count_matches_real_eligible_candidates(sessions, tmp_path, monkeypatch):
    """详情计数等于真实可重审候选数，而不是 stage 的 failed_count。"""

    with sessions() as session:
        job_id, candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        assert len(candidates) == 2
        assert asyncio.run(_counts(job_id))[job_id] == 2

        # 把其中一个候选标成人工触碰：stage 汇总仍是 2 个 failed，计数必须降到 1，
        # 证明计数跟随真实候选条件而非 failed_count。
        target = session.get(QuestionCandidate, candidates[0].id)
        evidence = dict(target.split_evidence)
        evidence["human_content_edited"] = True
        target.split_evidence = evidence
        session.commit()
        assert session.get(ImportJob, job_id).stage_states["ai_review"]["failed_count"] == 2
        assert asyncio.run(_counts(job_id))[job_id] == 1


def test_semantic_and_material_failures_are_never_counted(sessions, tmp_path, monkeypatch):
    """语义 needs_review、素材失效、身份/配置失败的候选都不计入可重审数。"""

    with sessions() as session:
        seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        first, second = candidates[0].id, candidates[1].id

        def reviewer(request):
            if request["candidate_id"] == str(first):
                raise OSError("injected transport failure")
            return _review_response(request, source_answer="present", generated_answer=None)

        run_ai_review(session, job_id, reviewer=reviewer)
        _mark_embedding_failed(session, job_id)
        assert asyncio.run(_counts(job_id))[job_id] == 1, "只有技术失败那一题可重审"

        # 语义候选即使把问题码换成技术码也不可重审（它不是 failed 结论）。
        assert session.get(QuestionCandidate, second).split_evidence["ai_review"]["status"] == "needs_review"

        # 素材/身份/配置类问题码不得冒充可恢复技术失败。
        for code in (
            "ai_review_source_invalid", "ai_review_model_unavailable",
            "ai_review_model_mismatch", "ai_review_image_coverage",
            "ai_review_identity_mismatch", "ai_review_structural_gate",
        ):
            target = session.get(QuestionCandidate, first)
            evidence = dict(target.split_evidence)
            record = dict(evidence["ai_review"])
            record["issues"] = [{"code": code, "message": "非技术"}]
            evidence["ai_review"] = record
            target.split_evidence = evidence
            session.commit()
            assert asyncio.run(_counts(job_id))[job_id] == 0, code


def test_unauthorized_caller_gets_zero_count_and_cannot_submit(sessions, tmp_path, monkeypatch):
    """无权者既看不到计数也不能提交；管理员可提交。"""

    from app.api.dependencies import Identity, UserRole
    from app.utils.errors import BusinessError, ErrorCode

    outsider = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        assert asyncio.run(_counts(job_id))[job_id] == 2
        assert asyncio.run(_counts(job_id, identity=outsider))[job_id] == 0

        async def submit_as_outsider():
            try:
                await _submit(job_id, uuid.uuid4(), identity=outsider)
            except BusinessError as exc:
                return exc.code
            return None

        assert asyncio.run(submit_as_outsider()) == ErrorCode.PERMISSION_DENIED
        assert _marker(session, job_id) == {}, "无权者不得写入任何重审状态"


# ------------------------------------------------------- 提交、幂等与冻结输入


def test_submit_records_independent_budget_and_keeps_frozen_inputs(sessions, tmp_path, monkeypatch):
    """提交写入 pending 与独立预算 5/10，且 stage_inputs/绑定摘要逐字节不变。"""

    with sessions() as session:
        job_id, candidates, snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        before = session.get(ImportJob, job_id, populate_existing=True)
        inputs_hash = canonical_hash(before.stage_inputs)
        inputs_bytes = json.dumps(before.stage_inputs, sort_keys=True, ensure_ascii=False)
        binding = session.get(ModelBinding, uuid.UUID(snapshot["binding_id"]))
        binding_version = binding.config_version
        embedding_snapshot = before.stage_inputs.get("embedding_binding_snapshot")

        operation = uuid.uuid4()
        _job, dispatch = asyncio.run(_submit(job_id, operation))
        assert dispatch is True

        session.expire_all()
        after = session.get(ImportJob, job_id, populate_existing=True)
        assert after.status is ImportJobStatus.queued
        assert after.current_stage is ImportJobStage.embedding
        assert after.error_code is None
        # 冻结输入逐字节不变：既不改绑定，也不重签 config hash。
        assert canonical_hash(after.stage_inputs) == inputs_hash
        assert json.dumps(after.stage_inputs, sort_keys=True, ensure_ascii=False) == inputs_bytes
        assert after.stage_inputs.get("embedding_binding_snapshot") == embedding_snapshot
        assert session.get(ModelBinding, uuid.UUID(snapshot["binding_id"])).config_version == binding_version

        marker = _marker(session, job_id)
        assert marker["status"] == "pending"
        assert marker["operation_id"] == str(operation)
        assert marker["request_parameters"] == {"max_attempts": 5, "retry_delay_seconds": 10}
        assert sorted(marker["candidate_ids"]) == sorted(str(row.id) for row in candidates)
        assert marker["input_fingerprint"] == inputs_hash
        # 只重排 embedding/dedup/routing，不触碰识别与裁剪产物。
        for stage in ("embedding", "deduplicating", "routing"):
            assert after.stage_states[stage] == {
                "status": "pending", "recovery_operation_id": str(operation)
            }
        assert after.stage_states["extracting_questions"]["status"] == "succeeded"


def test_same_operation_resubmit_is_idempotent_and_keeps_budget(sessions, tmp_path, monkeypatch):
    """同一 operation 重复提交（含响应丢失重提）不刷新预算、不重复派发。"""

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        operation = uuid.uuid4()

        _job, dispatch = asyncio.run(_submit(job_id, operation))
        assert dispatch is True
        marker_first = _marker(session, job_id)

        _job, replay_dispatch = asyncio.run(_submit(job_id, operation))
        assert replay_dispatch is False, "重提不得再次派发"
        assert _marker(session, job_id) == marker_first, "重提不得改动 operation 状态或预算"


def test_different_operation_while_active_is_rejected(sessions, tmp_path, monkeypatch):
    """已有 pending 重审时，另一个 operation 被拒且不覆盖原状态。"""

    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        operation = uuid.uuid4()
        asyncio.run(_submit(job_id, operation))
        marker_first = _marker(session, job_id)

        async def second():
            try:
                await _submit(job_id, uuid.uuid4())
            except BusinessError as exc:
                return exc.code
            return None

        assert asyncio.run(second()) == ErrorCode.IDEMPOTENCY_CONFLICT
        assert _marker(session, job_id) == marker_first


def test_concurrent_different_operations_admit_exactly_one(sessions, tmp_path, monkeypatch):
    """真实两个 session 抢同一 job 行锁：不同 operation 并发只接纳一个。"""

    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)

    operations = [uuid.uuid4(), uuid.uuid4()]

    async def attempt(operation):
        async with TestSessionLocal() as db:
            try:
                _job, dispatch = await retry_ai_review(
                    db, job_id=job_id, operation_id=operation, identity=ADMIN
                )
            except BusinessError as exc:
                return ("denied", exc.code)
            return ("accepted", dispatch)

    async def run():
        return await asyncio.gather(*(attempt(op) for op in operations))

    results = asyncio.run(run())
    accepted = [item for item in results if item[0] == "accepted"]
    denied = [item for item in results if item[0] == "denied"]
    assert len(accepted) == 1, results
    assert len(denied) == 1 and denied[0][1] == ErrorCode.IDEMPOTENCY_CONFLICT

    with sessions() as session:
        marker = _marker(session, job_id)
        assert marker["operation_id"] in {str(op) for op in operations}
        assert marker["status"] == "pending"
        assert marker["request_parameters"] == {"max_attempts": 5, "retry_delay_seconds": 10}


def test_old_operation_stays_idempotent_forever(sessions, tmp_path, monkeypatch):
    """历史 operation 永久幂等：新轮重审后重提旧 op 不改动当前状态。"""

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        first_op = uuid.uuid4()
        asyncio.run(_submit(job_id, first_op))

        # 该轮已跑完（succeeded 且管线收尾），随后再次基础设施失败，发起新一轮。
        job = session.get(ImportJob, job_id, populate_existing=True)
        states = dict(job.stage_states)
        marker = dict(states[RECOVERY_STATE])
        marker.update(status="succeeded", pipeline_finished_at="2026-10-15T00:00:00+00:00")
        states[RECOVERY_STATE] = marker
        job.stage_states = states
        session.commit()
        _mark_embedding_failed(session, job_id)

        second_op = uuid.uuid4()
        _job, dispatch = asyncio.run(_submit(job_id, second_op))
        assert dispatch is True
        current = _marker(session, job_id)
        assert current["operation_id"] == str(second_op)

        # 重提第一轮 operation：只读返回，不覆盖当前轮。
        _job, replay_dispatch = asyncio.run(_submit(job_id, first_op))
        assert replay_dispatch is False
        assert _marker(session, job_id) == current
        assert any(
            item.get("operation_id") == str(first_op)
            for item in current.get("_history", [])
        ), "旧 operation 必须留在历史里以维持永久幂等"


# --------------------------------------------------------------- 候选与任务筛选


def test_published_and_linked_candidates_are_not_selected(sessions, tmp_path, monkeypatch):
    """已建立正式试卷关系（PaperQuestion）的候选不进入重审范围。"""

    with sessions() as session:
        job_id, candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        job = session.get(ImportJob, job_id, populate_existing=True)
        question = Question(
            question_type=QuestionType.subjective,
            stem_text="已发布题",
            content_fingerprint="0" * 64,
            quality_status=QuestionQuality.active,
        )
        session.add(question)
        session.flush()
        # 同一试卷已被 fixture 的旧正式任务占用 source_order 1/2，这里另取序号。
        session.add(PaperQuestion(
            paper_id=job.paper_id, question_id=question.id, candidate_id=candidates[0].id,
            source_order=99, question_no="99", linked_by_job_id=job_id,
        ))
        session.commit()

        assert asyncio.run(_counts(job_id))[job_id] == 1


def test_passed_and_needs_review_candidates_are_not_selected(sessions, tmp_path, monkeypatch):
    """正常 passed 与语义 needs_review 的候选都不是重审目标。"""

    with sessions() as session:
        seeded, job_id, _candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        state = {"first": None}

        def reviewer(request):
            if state["first"] is None:
                state["first"] = request["candidate_id"]
                return _review_response(request, generated_answer="1", generated_solution="2")
            return _review_response(request, source_answer="present", generated_answer=None)

        run_ai_review(session, job_id, reviewer=reviewer)
        _mark_embedding_failed(session, job_id)
        assert asyncio.run(_counts(job_id))[job_id] == 0


@pytest.mark.parametrize(
    "mutate", ["cancelled", "result_deleted", "newer_job", "finalized", "already_running"]
)
def test_non_current_or_finalized_jobs_are_rejected(sessions, tmp_path, monkeypatch, mutate):
    """取消、结果删除、被更新任务替代、审核已定稿、审核仍在跑的任务一律不可重审。"""

    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        job = session.get(ImportJob, job_id, populate_existing=True)
        if mutate == "cancelled":
            job.cancel_requested = True
        elif mutate == "result_deleted":
            job.status = ImportJobStatus.result_deleted
        elif mutate == "newer_job":
            # PostgreSQL now() 是事务时间戳：同事务内两行 created_at 相同，必须显式
            # 拉开先后，避免把 UUID 随机次序当成新旧判据。
            session.add(ImportJob(
                batch_id=job.batch_id, paper_id=job.paper_id, job_type=job.job_type,
                status=ImportJobStatus.failed, current_stage=ImportJobStage.embedding,
                stage_inputs=dict(job.stage_inputs), stage_states={}, stage_outputs={},
                created_at=job.created_at + timedelta(seconds=1),
            ))
        elif mutate == "finalized":
            outputs = dict(job.stage_outputs or {})
            outputs["question_review"] = {"status": "finalized"}
            job.stage_outputs = outputs
        elif mutate == "already_running":
            states = dict(job.stage_states or {})
            states["ai_review"] = {**dict(states.get("ai_review") or {}), "status": "running"}
            job.stage_states = states
        session.commit()

        async def submit():
            try:
                await _submit(job_id, uuid.uuid4())
            except BusinessError as exc:
                return exc.code
            return None

        assert asyncio.run(submit()) == ErrorCode.TASK_NOT_RETRYABLE, mutate
        assert _marker(session, job_id) == {}


def test_retryable_count_is_zero_for_running_job(sessions, tmp_path, monkeypatch):
    """任务未到终态时计数为 0，且不读 failed_count。"""

    with sessions() as session:
        seeded, job_id, _candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        _fail_review(session, job_id)
        job = session.get(ImportJob, job_id, populate_existing=True)
        job.status = ImportJobStatus.running
        session.commit()
        assert asyncio.run(_counts(job_id))[job_id] == 0


# --------------------------------------------------------------------- 显式 API


async def test_retry_endpoint_returns_202_dto_and_dispatches_once(
    sessions, tmp_path, monkeypatch, client
):
    """HTTP 端点返回 202 与 ImportJobDto，并在提交后派发一次。"""

    dispatched: list[str] = []
    monkeypatch.setattr(
        "app.api.imports.dispatch_import_job.delay", lambda job_id: dispatched.append(job_id)
    )

    prepared = await _prepare(tmp_path, monkeypatch)
    job_id = prepared["job_id"]
    assert (await _counts(job_id))[job_id] == 2

    operation = uuid.uuid4()
    response = await client.post(RETRY_URL.format(job_id=job_id), json={"operation_id": str(operation)})
    assert response.status_code == 202, response.text
    body = response.json()
    assert body["id"] == str(job_id)
    assert body["paper_id"] == str(prepared["paper_id"])
    assert body["status"] == "queued"
    assert body["stage"] == "embedding"
    assert body["ai_review_retryable_count"] == 0, "重审已提交，可重审数归零"
    assert dispatched == [str(job_id)]

    detail = await client.get(f"/api/v1/imports/{job_id}")
    assert detail.status_code == 200
    assert detail.json()["ai_review_retryable_count"] == 0

    # 同 operation 重提：202、不重复派发、不刷新预算。
    replay = await client.post(RETRY_URL.format(job_id=job_id), json={"operation_id": str(operation)})
    assert replay.status_code == 202
    assert dispatched == [str(job_id)]


async def test_retry_endpoint_requires_uuid_operation_and_rejects_extra_fields(
    sessions, tmp_path, monkeypatch, client
):
    """body 必须是 UUID 的 operation_id，不接受额外配置覆盖。"""

    prepared = await _prepare(tmp_path, monkeypatch)
    job_id = prepared["job_id"]

    for payload in (
        {},
        {"operation_id": "not-a-uuid"},
        {"operation_id": str(uuid.uuid4()), "max_attempts": 9},
    ):
        response = await client.post(RETRY_URL.format(job_id=job_id), json=payload)
        assert response.status_code == 422, (payload, response.text)

    with sessions() as session:
        assert _marker(session, job_id) == {}


async def test_retry_endpoint_denies_non_admin_on_reprocess_job(
    sessions, tmp_path, monkeypatch, client
):
    """重处理任务只允许管理员重审；普通用户 403 且不写状态。"""

    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    prepared = await _prepare(tmp_path, monkeypatch)
    job_id = prepared["job_id"]

    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.uuid4(), role=UserRole.user
    )
    try:
        response = await client.post(
            RETRY_URL.format(job_id=job_id), json={"operation_id": str(uuid.uuid4())}
        )
    finally:
        app.dependency_overrides.pop(get_current_identity, None)

    assert response.status_code == 403, response.text
    with sessions() as session:
        assert _marker(session, job_id) == {}


async def test_retry_endpoint_reports_not_retryable_for_semantic_only_failures(
    sessions, tmp_path, monkeypatch, client
):
    """只有语义疑问时端点 422，且不产生 operation 状态。"""

    prepared = await _prepare(tmp_path, monkeypatch, technical=False)
    job_id = prepared["job_id"]

    response = await client.post(
        RETRY_URL.format(job_id=job_id), json={"operation_id": str(uuid.uuid4())}
    )
    assert response.status_code == 422, response.text
    with sessions() as session:
        assert _marker(session, job_id) == {}


# ------------------------------------------------- 失败续跑（普通重试，不换 operation）


def test_ordinary_retry_resumes_same_recovery_job_without_refreshing_budget(
    sessions, tmp_path, monkeypatch
):
    """重审后基础设施失败：普通重试续原 job 原 operation，不刷新预算。"""

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        operation = uuid.uuid4()
        asyncio.run(_submit(job_id, operation))
        _mark_embedding_failed(session, job_id)
        marker_before = _marker(session, job_id)
        assert marker_before["operation_id"] == str(operation)
        assert marker_before["status"] == "pending"

        async def retry():
            async with TestSessionLocal() as db:
                return await retry_job(db, job_id=job_id, identity=ADMIN)

        job = asyncio.run(retry())
        assert job.status is ImportJobStatus.queued
        session.expire_all()
        marker_after = _marker(session, job_id)
        assert marker_after["operation_id"] == str(operation), "普通重试不得换 operation"
        assert marker_after["request_parameters"] == marker_before["request_parameters"]
        assert marker_after["candidate_ids"] == marker_before["candidate_ids"]


def test_ordinary_retry_still_rejects_plain_manifest_jobs(sessions, tmp_path, monkeypatch):
    """没有重审 marker 的 manifest 任务仍必须走批次项重试端点。"""

    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as session:
        seeded, job_id, _candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        job = session.get(ImportJob, job_id, populate_existing=True)
        session.add(ImportBatchItem(
            batch_id=job.batch_id, paper_id=job.paper_id, job_id=job.id,
            source_order=1, source_url="https://example.invalid/1",
            status=ImportBatchItemStatus.failed,
        ))
        # manifest 准入只作用于初次导入任务。
        job.job_type = ImportJobType.initial_import
        job.status = ImportJobStatus.failed
        job.current_stage = ImportJobStage.embedding
        session.commit()

        async def retry():
            async with TestSessionLocal() as db:
                try:
                    await retry_job(db, job_id=job_id, identity=ADMIN)
                except BusinessError as exc:
                    return exc.code
                return None

        assert asyncio.run(retry()) == ErrorCode.TASK_NOT_RETRYABLE
        assert _marker(session, job_id) == {}


# ------------------------------------------------------- P2 锁序（真实两会话竞争）


def _backend_pid(session) -> int:
    return session.execute(text("SELECT pg_backend_pid()")).scalar()


def _worker_locks(observer, pid: int) -> list[tuple[str, bool]]:
    """读取某个后端当前持有的对象级锁（关系名, 是否已授予）。"""

    return [
        (row[0], row[1])
        for row in observer.execute(text("""
            SELECT c.relname, l.granted
            FROM pg_locks l JOIN pg_class c ON c.oid = l.relation
            WHERE l.pid = :pid AND c.relname IS NOT NULL
        """), {"pid": pid}).all()
    ]


def _worker_waiting_on_transaction(observer, pid: int) -> bool:
    """该后端是否正在等待其他事务的行锁（未被授予的 transactionid 锁）。"""

    return bool(observer.execute(text("""
        SELECT 1 FROM pg_locks
        WHERE pid = :pid AND locktype = 'transactionid' AND granted = false
    """), {"pid": pid}).first())


def test_recovery_claim_takes_configuration_locks_before_job_row(
    sessions, tmp_path, monkeypatch, sync_session_factory
):
    """显式重审的向量领取必须先拿配置范围锁，再拿任务行锁，与整批推进同序。

    真实验证方式：主会话持住任务行锁，工作线程进入 ``_claim``。若顺序是
    「配置→job」，工作线程会在**已持有** purpose/binding 锁的情况下等待 job 行；
    若顺序反了（旧缺陷），它一进门就会卡在 job 行上，一个配置锁都不持有。
    用 ``pg_locks`` 观察实际锁状态来区分两者，而不是断言调用次序。
    """

    from app.services.imports.stages import embed

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        asyncio.run(_submit(job_id, uuid.uuid4()))

    state: dict = {}
    started = threading.Event()

    def worker():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as worker_session:
                state["pid"] = _backend_pid(worker_session)
                started.set()
                try:
                    embed._claim(worker_session, job_id)
                    state["result"] = "claimed"
                except Exception as exc:  # noqa: BLE001 — 记录任何结果，断言在下面
                    state["result"] = f"{type(exc).__name__}:{getattr(exc, 'code', None)}"
        finally:
            engine.dispose()

    with sync_session_factory() as blocker:
        # 主会话先占住任务行，模拟另一个 worker 正持锁推进。
        blocker.execute(
            text("SELECT id FROM import_jobs WHERE id = :job FOR UPDATE"), {"job": str(job_id)}
        )
        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        assert started.wait(timeout=10), "工作线程未启动"

        deadline = time.monotonic() + 10
        observed: list[tuple[str, bool]] = []
        while time.monotonic() < deadline:
            with sync_session_factory() as observer:
                locks = _worker_locks(observer, state["pid"])
                waiting = _worker_waiting_on_transaction(observer, state["pid"])
            observed = locks
            if waiting and any(name in {"model_bindings", "model_purpose_controls"} for name, _ in locks):
                break
            time.sleep(0.02)

        held = {name for name, granted in observed if granted}
        assert "model_purpose_controls" in held, observed
        assert "model_bindings" in held, observed
        with sync_session_factory() as observer:
            assert _worker_waiting_on_transaction(observer, state["pid"]) is True, observed

        blocker.rollback()
        thread.join(timeout=15)

    assert not thread.is_alive(), "工作线程未在释放行锁后结束"
    assert state["result"] == "claimed", state["result"]


def test_manifest_advance_and_recovery_claim_share_lock_order(
    sessions, tmp_path, monkeypatch, sync_session_factory
):
    """整批推进与重审领取不再互相死锁：两侧都能在对方持锁时完成。

    真实复现 P2：``advance_batch`` 沿「配置→批次→试卷」取锁，重审领取必须同序。
    这里让整批推进在持配置锁的情况下并发跑，重审领取也必须能完成而不是互相等待。
    """

    from app.services.imports.batch_execution import advance_batch
    from app.services.imports.stages import embed

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        asyncio.run(_submit(job_id, uuid.uuid4()))

    results: dict = {}

    def run_claim():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as worker_session:
                worker_session.execute(text("SET LOCAL lock_timeout = '10s'"))
                try:
                    embed._claim(worker_session, job_id)
                    results["claim"] = "claimed"
                except Exception as exc:  # noqa: BLE001
                    results["claim"] = f"{type(exc).__name__}:{getattr(exc, 'code', None)}"
        finally:
            engine.dispose()

    def run_advance():
        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with sessionmaker(bind=engine, expire_on_commit=False)() as session_:
                session_.execute(text("SET LOCAL lock_timeout = '10s'"))
                try:
                    advance_batch(session_, job.batch_id)
                    results["advance"] = "advanced"
                except Exception as exc:  # noqa: BLE001
                    results["advance"] = f"{type(exc).__name__}"
        finally:
            engine.dispose()

    with sessions() as session:
        job = session.get(ImportJob, job_id, populate_existing=True)

    threads = [threading.Thread(target=run_claim, daemon=True), threading.Thread(target=run_advance, daemon=True)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
        assert not thread.is_alive(), f"死锁：{results}"

    assert "DeadlockDetected" not in str(results), results
    assert "LockNotAvailable" not in str(results), results
    assert results.get("claim") == "claimed", results
