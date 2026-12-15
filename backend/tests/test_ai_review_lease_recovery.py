"""AI 审核租约的异常退出自释放与真实 fork 生命周期回归。

按已确认合同编写：
- ``stage_states.ai_review.attempt_executor`` 是每次 run 独立的执行者凭据，
  ``attempt_owner`` 仍是 worker 树身份；只有执行者可证明死亡才允许恢复，
  不得以「树死了」越过仍存活或不可判定的执行者。
- 旧记录（无 ``attempt_executor``）沿树证明恢复。
- 异常退出按 token/owner/executor 与 job/config/source 的 CAS 自释放为
  ``pending`` 并换新 token，保留 ``questions`` 与 ``model_calls``；
  cleanup 自身失败不得覆盖原异常。
- 无 owner、异机 owner、无法判定的 owner 一律保守，不恢复。

真实进程用 ``os.fork`` 产生（只操作本用例自己创建的凭据目录与进程）；
子进程关闭不需要的管道端，父进程用 pipe 做明确同步点，不用 sleep 轮询。
"""

from __future__ import annotations

import os
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.models import ImportJob, ImportJobStage, ImportJobStatus
from app.services.imports import worker_leases as leases
from app.services.imports.ai_review_config import AI_REVIEW_SCHEMA
from tests.conftest import USER_ID

_uses_business_tables = pytest.mark.usefixtures("clean_business_tables")

REGISTER = "register_ai_review_executor"
DEAD_PROBE = "dead_ai_review_executors"

# 哨兵：区分「键不存在」（旧记录）与「键存在但为空」。
_OMIT = object()


def _missing_support() -> str | None:
    missing = [name for name in (REGISTER, DEAD_PROBE) if not hasattr(leases, name)]
    if missing:
        return (
            "worker_leases 尚未提供执行者凭据入口 "
            f"{'、'.join(missing)}；本用例验证真实执行者死亡证明，"
            "不能用目录存在性替代"
        )
    return None


def _require_executor_support():
    """实现未落地时给出可读失败，不伪装成通过。"""

    reason = _missing_support()
    if reason:
        pytest.fail(reason)


def _register_executor(directory):
    """登记执行者凭据，返回 ``(executor_id, fd)``。"""

    reason = _missing_support()
    if reason:
        raise RuntimeError(reason)
    result = getattr(leases, REGISTER)(directory)
    executor, fd = result
    assert isinstance(executor, str) and executor, result
    assert isinstance(fd, int), "执行者登记必须返回可关闭的 fd"
    return executor, fd


def _dead_executors(directory):
    reason = _missing_support()
    if reason:
        raise RuntimeError(reason)
    return getattr(leases, DEAD_PROBE)(directory)


# ------------------------------------------------------------------ 进程辅助


class _ForkedCredential:
    """父进程侧句柄：持有管道与子进程，负责回收自己创建的 fd 与子进程。"""

    def __init__(self, pid, ready_read, hold_write):
        self.pid = pid
        self._ready_read = ready_read
        self._hold_write = hold_write

    def wait_ready(self) -> str:
        """等子进程登记完成并返回其凭据 ID；子进程异常退出时明确失败。"""

        chunks = b""
        while not chunks.endswith(b"\n"):
            piece = os.read(self._ready_read, 256)
            if not piece:
                raise AssertionError("子进程未完成执行者登记就退出")
            chunks += piece
        return chunks[:-1].decode()

    def release(self) -> None:
        """关闭保持管道（子进程读到 EOF 后退出），并回收 fd 与子进程。"""

        if self._hold_write is not None:
            os.close(self._hold_write)
            self._hold_write = None
        if self._ready_read is not None:
            os.close(self._ready_read)
            self._ready_read = None
        try:
            os.waitpid(self.pid, 0)
        except ChildProcessError:
            pass


def _fork_executor(directory) -> _ForkedCredential:
    """fork 一个持有执行者凭据的子进程；返回父进程侧句柄。

    子进程立刻关闭自己那份 ``hold_write`` 与不用的 ``ready_read``：否则父进程
    关闭写端不会让子进程读到 EOF，实装后必然死锁。
    """

    ready_read, ready_write = os.pipe()
    hold_read, hold_write = os.pipe()
    pid = os.fork()
    if pid == 0:  # pragma: no cover - 子进程分支
        os.close(ready_read)
        os.close(hold_write)
        status = 0
        try:
            executor, fd = _register_executor(directory)
            os.write(ready_write, f"{executor}\n".encode())
            os.read(hold_read, 1)
            os.close(fd)
        except BaseException:
            status = 1
        finally:
            os._exit(status)
    os.close(ready_write)
    os.close(hold_read)
    return _ForkedCredential(pid, ready_read, hold_write)


def _dead_executor(directory) -> str:
    """产生一个已登记且已死亡的真实执行者凭据，返回其 ID。"""

    handle = _fork_executor(directory)
    executor = handle.wait_ready()
    handle.release()
    return executor


# ------------------------------------------------------- 执行者凭据（新合同）


def test_live_executor_is_not_dead_while_tree_owner_lives(tmp_path):
    """树与执行者都活着时，两者都不可判死。"""

    _require_executor_support()
    trees = tmp_path / "worker-leases"
    owner, tree_fd = leases.register_instance(trees)
    executor, executor_fd = _register_executor(trees)
    try:
        assert owner not in leases.dead_instances(trees)
        assert executor not in _dead_executors(trees)
    finally:
        os.close(executor_fd)
        os.close(tree_fd)


def test_live_orphan_executor_is_not_dead_after_tree_exit(tmp_path):
    """树已死但执行者仍存活时，执行者不可判死。"""

    _require_executor_support()
    trees = tmp_path / "worker-leases"
    owner, tree_fd = leases.register_instance(trees)
    os.close(tree_fd)
    assert leases.dead_instances(trees) == [owner]

    handle = _fork_executor(trees)
    try:
        executor = handle.wait_ready()
        assert executor not in _dead_executors(trees)
    finally:
        handle.release()
    assert executor in _dead_executors(trees)


def test_dead_executor_under_live_tree_is_dead(tmp_path):
    """树仍活着，但执行者已退出时可判死。"""

    _require_executor_support()
    trees = tmp_path / "worker-leases"
    owner, tree_fd = leases.register_instance(trees)
    try:
        executor = _dead_executor(trees)
        assert owner not in leases.dead_instances(trees)
        assert executor in _dead_executors(trees)
    finally:
        os.close(tree_fd)


def test_unverifiable_executor_registry_is_conservative(tmp_path):
    """无法判定的执行者目录一律不判死。"""

    _require_executor_support()
    assert _dead_executors(tmp_path / "missing") == []
    not_a_directory = tmp_path / "not-a-directory"
    not_a_directory.write_text("x")
    assert _dead_executors(not_a_directory) == []


# ------------------------------------------------- 异常退出自释放（DB 行为）


def _ai_review_job(db, *, owner, executor=_OMIT, token="tok-1", questions=None):
    """建立处于 AI 审核 running 的 embedding 阶段任务。

    ``executor=_OMIT`` 表示完全不带 ``attempt_executor`` 键（旧记录形态）；
    显式传 ``None`` 则键存在但值为空，两者语义不同。
    """

    from app.models import ImportBatch, ImportJobType, Paper

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="lease", source_provider="local_upload")
    db.add_all([batch, paper])
    db.flush()
    state = {
        "schema": AI_REVIEW_SCHEMA, "status": "running", "attempt_token": token,
        "attempt_owner": owner,
        "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
        "questions": questions if questions is not None else {},
        "finished_count": 0,
    }
    if executor is not _OMIT:
        state["attempt_executor"] = executor
    job = ImportJob(
        batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running, current_stage=ImportJobStage.embedding,
        stage_states={"extracting_questions": {"status": "succeeded"}, "ai_review": state},
        stage_inputs={}, stage_outputs={},
    )
    db.add(job)
    db.commit()
    return job


@_uses_business_tables
def test_release_keeps_questions_and_budget_but_rotates_token(sync_session_factory, tmp_path):
    """自释放只把状态退回 pending 并换 token，保留 questions 与 model_calls。"""

    owner, fd = leases.register_instance(tmp_path / "worker-leases")
    try:
        questions = {
            "cand-1": {"status": "running", "model_calls": 1, "logical_call_id": str(uuid.uuid4())},
            "cand-2": {"status": "passed", "model_calls": 1, "logical_call_id": str(uuid.uuid4())},
        }
        with sync_session_factory() as db:
            job = _ai_review_job(db, owner=owner, questions=questions)
            assert leases.release_attempt(job, owner, "tok-1") is True
            db.commit()
            db.refresh(job)
            state = job.stage_states["ai_review"]
            assert state["status"] == "pending"
            assert state["attempt_token"] != "tok-1"
            assert state["attempt_owner"] is None
            assert state["questions"] == questions
    finally:
        os.close(fd)


@_uses_business_tables
def test_release_rejects_wrong_token_or_owner(sync_session_factory, tmp_path):
    """token/owner 任一不符都不释放，避免抢占仍在执行的审核。"""

    owner, fd = leases.register_instance(tmp_path / "worker-leases")
    try:
        with sync_session_factory() as db:
            job = _ai_review_job(db, owner=owner)
            assert leases.release_attempt(job, owner, "other-token") is False
            assert leases.release_attempt(job, str(uuid.uuid4()), "tok-1") is False
            db.refresh(job)
            assert job.stage_states["ai_review"]["status"] == "running"
    finally:
        os.close(fd)


@_uses_business_tables
def test_recovery_requires_proven_dead_executor(sync_session_factory, tmp_path):
    """有 executor 的新记录：树死但 executor 不可判定时不恢复。"""

    trees = tmp_path / "worker-leases"
    owner, fd = leases.register_instance(trees)
    os.close(fd)  # 树已死
    with sync_session_factory() as db:
        job = _ai_review_job(db, owner=owner, executor=str(uuid.uuid4()))
        calls = []
        # executor 目录里没有对应凭据 → 不可判定 → 保守不恢复。
        assert leases.recover_dead_leases(db, directory=trees, dispatcher=calls.append) == 0
        db.refresh(job)
        assert job.stage_states["ai_review"]["status"] == "running"
        assert calls == []


@_uses_business_tables
def test_recovery_by_dead_executor_under_live_tree(sync_session_factory, tmp_path):
    """真实死亡 executor + 存活树：recover 读回 pending 且预算保留。"""

    _require_executor_support()
    trees = tmp_path / "worker-leases"
    owner, tree_fd = leases.register_instance(trees)
    try:
        executor = _dead_executor(trees)
        questions = {
            "cand-1": {"status": "running", "model_calls": 1, "logical_call_id": str(uuid.uuid4())},
        }
        with sync_session_factory() as db:
            job = _ai_review_job(db, owner=owner, executor=executor, questions=questions)
            calls = []
            assert leases.recover_dead_leases(db, directory=trees, dispatcher=calls.append) == 1
            db.refresh(job)
            state = job.stage_states["ai_review"]
            assert state["status"] == "pending"
            assert state["attempt_token"] != "tok-1"
            assert state["attempt_owner"] is None
            assert state["attempt_executor"] is None
            assert state["questions"] == questions
            assert calls == [str(job.id)]
            job.status = ImportJobStatus.succeeded
            db.commit()
    finally:
        os.close(tree_fd)


@_uses_business_tables
def test_legacy_record_without_executor_recovers_on_tree_death(sync_session_factory, tmp_path):
    """旧记录（完全没有 attempt_executor 键）仍按树死亡恢复。"""

    trees = tmp_path / "worker-leases"
    owner, fd = leases.register_instance(trees)
    os.close(fd)
    with sync_session_factory() as db:
        job = _ai_review_job(db, owner=owner, executor=_OMIT)
        assert "attempt_executor" not in job.stage_states["ai_review"]
        calls = []
        assert leases.recover_dead_leases(db, directory=trees, dispatcher=calls.append) == 1
        db.refresh(job)
        assert job.stage_states["ai_review"]["status"] == "pending"
        assert calls == [str(job.id)]
        job.status = ImportJobStatus.succeeded
        db.commit()


@_uses_business_tables
def test_unknown_and_foreign_owner_are_conservative(sync_session_factory, tmp_path):
    """无 owner 与异机 owner 都不恢复。"""

    trees = tmp_path / "worker-leases"
    trees.mkdir(parents=True, exist_ok=True)
    with sync_session_factory() as db:
        for owner in (None, str(uuid.uuid4())):
            job = _ai_review_job(db, owner=owner)
            calls = []
            assert leases.recover_dead_leases(db, directory=trees, dispatcher=calls.append) == 0
            db.refresh(job)
            assert job.stage_states["ai_review"]["status"] == "running"
            assert calls == []


@_uses_business_tables
def test_abnormal_exit_after_real_claim_self_releases_own_token(
    sync_session_factory, tmp_path, monkeypatch
):
    """真实领取并提交后发生异常：只释放自己的 token，预算不变。

    先让引擎用真实新 AI 配置与真实候选完成 ``_claim_run``/``_claim_candidate``
    的提交，再把 ``_save`` 换成抛 ``SQLAlchemyError``——异常发生在「已持有 run」
    之后，而不是从未领取。
    """

    from sqlalchemy.exc import SQLAlchemyError

    from app.services.imports import ai_review as engine
    from tests.test_ai_review_engine import (
        _confirmed_candidates,
        _review_response,
        _seed_review_binding,
    )

    with sync_session_factory() as db:
        _seeded, job_id, _candidates, _gateway = _confirmed_candidates(db, tmp_path, monkeypatch)
        _seed_review_binding(db, db.get(ImportJob, job_id))
        claimed: dict[str, str] = {}

        def exploding_save(_db, run, *_args, **_kwargs):
            # run.token 是本次真实领取并已提交的 token。
            claimed["token"] = run.token
            raise SQLAlchemyError("simulated commit failure")

        monkeypatch.setattr(engine, "_save", exploding_save)
        with pytest.raises(SQLAlchemyError):
            engine.run_ai_review(
                db, job_id,
                reviewer=lambda request: _review_response(
                    request, generated_answer="1", generated_solution="2"
                ),
            )
        assert claimed.get("token"), "引擎必须先真实领取 run 才可能触发本用例"

    # 用新会话读回持久化状态，避免复用失败事务里的 ORM 身份。
    with sync_session_factory() as db:
        job = db.get(ImportJob, job_id)
        state = job.stage_states["ai_review"]
        assert state["status"] == "pending", (
            "异常退出必须自释放为 pending，否则同 owner 的普通 retry 会被 Superseded 永久卡死"
        )
        assert state["attempt_token"] != claimed["token"]
        assert state["attempt_owner"] is None
        # 预算与逐题账本不能被 cleanup 抹掉。
        assert state["questions"], "自释放必须保留 questions 账本"
        assert all(
            entry.get("model_calls") == 1 for entry in state["questions"].values()
        ), state["questions"]


@_uses_business_tables
def test_exception_without_claim_never_releases_another_owner_token(
    sync_session_factory, tmp_path, monkeypatch
):
    """未获得 run 的异常不得释放别人的旧 token。

    用真实新 AI 配置的任务，把已有 running 租约伪造成「其他 owner、未知存活状态」：
    引擎必须抛 Superseded 并原样保留该 token，而不是替别人释放。
    """

    from app.services.imports import ai_review as engine
    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
    from tests.test_ai_review_engine import _confirmed_candidates, _seed_review_binding

    with sync_session_factory() as db:
        _seeded, job_id, _candidates, _gateway = _confirmed_candidates(db, tmp_path, monkeypatch)
        _seed_review_binding(db, db.get(ImportJob, job_id))
        foreign_owner = str(uuid.uuid4())
        job = db.get(ImportJob, job_id)
        states = dict(job.stage_states)
        states["ai_review"] = {
            "schema": AI_REVIEW_SCHEMA, "status": "running",
            "attempt_token": "tok-other", "attempt_owner": foreign_owner,
            "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
            "questions": {}, "finished_count": 0,
        }
        job.stage_states = states
        db.commit()

        calls = []
        with pytest.raises(ImportStageSuperseded):
            engine.run_ai_review(db, job_id, reviewer=lambda request: calls.append(request))
        assert calls == []

    with sync_session_factory() as db:
        job = db.get(ImportJob, job_id)
        state = job.stage_states["ai_review"]
        assert state["status"] == "running"
        assert state["attempt_token"] == "tok-other"
        assert state["attempt_owner"] == foreign_owner
