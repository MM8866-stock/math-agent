"""新版精识别：题干在向量请求飞行期间被人工改写时，旧向量不得绑定到新正文。

纯内存替身：只替换数据库会话、锁读与向量落库，候选行、内容摘要和失败记录
都用真实实现。审核允许在向量请求返回前 PATCH 题干，因此写回前必须逐题核对
请求发出时记录的内容摘要。
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

import pytest

import app.services.imports.stages.embed as embedding_stage
from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION
from app.services.imports.stages.embed import _Attempt, run_embedding
from app.services.imports.stages.prepare_pdf import (
    ImportStageError,
    ImportStageSuperseded,
)
from app.services.questions.embedding_text import (
    build_embedding_text,
    embedding_content_hash,
)
from app.services.questions.embeddings import (
    EmbeddingRepositoryError,
    _candidate_content,
)
from app.services.questions.source_review import SUPERSEDED_SOURCE_ORDER_BASE

ATTEMPT_TOKEN = "embedding-attempt-1"
OLD_STEM = "1. 求 $x+1$ 的值"
NEW_STEM = "1. 求 $x+2$ 的值"
# 维度校验由被替换的 upsert_candidate_embeddings 负责，这里只跟踪向量归属。
OLD_VECTOR = [0.25, 0.5, 0.75]


@pytest.fixture(autouse=True)
def _isolate_embedding_stage(monkeypatch):
    """此文件只验向量写回围栏；审核和恢复配置锁由真实数据库套件覆盖。"""
    # run_embedding 在函数体内 ``from ... import run_ai_review``，模块属性不在此处，
    # 只能按来源模块打桩。
    monkeypatch.setattr(
        "app.services.imports.ai_review.run_ai_review", lambda db, job_id: None
    )
    monkeypatch.setattr(
        embedding_stage,
        "_locked_embedding_job",
        lambda db, job_id: embedding_stage._locked_job(db, job_id),
    )


class _MemorySession:
    """只承接事务与审计写入的会话替身：用来断言“什么都没有落库”。

    ``commit`` 与 ``rollback`` 都会释放锁，但语义不同：失败收尾的 commit 发生在
    仍持锁时（回调拿到 ``held=True``），随后 ``run_embedding`` 的 rollback 只是
    释放本次会话。两个回调分别携带“释放前是否持锁”，调用方据此还原真实时序，
    不能再用一次 rollback 充当“领取锁已释放、失败尚未写入”的旧窗口。
    """

    def __init__(
        self,
        *,
        job: ImportJob,
        candidates: list[QuestionCandidate],
        on_commit_release=None,
        on_rollback_release=None,
    ) -> None:
        self.job = job
        self.candidates = list(candidates)
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0
        self.audits: list[object] = []
        self.lock_held = False
        self.lock_calls = 0
        self.on_commit_release = on_commit_release
        self.on_rollback_release = on_rollback_release

    def lock_job(self) -> ImportJob:
        """加锁并返回任务，记录加锁次数。"""
        self.lock_held = True
        self.lock_calls += 1
        return self.job

    def rollback(self) -> None:
        """释放锁、累加回滚次数；回调在释放后触发。"""
        held = self.lock_held
        self.lock_held = False
        self.rollbacks += 1
        if self.on_rollback_release is not None:
            self.on_rollback_release(self, held)

    def commit(self) -> None:
        """释放锁并累加提交次数；回调携带提交时是否仍持锁。"""
        held = self.lock_held
        self.lock_held = False
        self.commits += 1
        if self.on_commit_release is not None:
            self.on_commit_release(self, held)

    def flush(self) -> None:
        """累加 flush 次数。"""
        self.flushes += 1

    def add(self, row) -> None:
        """收集写入的审计行。"""
        self.audits.append(row)


class _RowsSession:
    """只承接候选行查询的会话替身：活动性过滤由 _candidate_rows 自己完成。"""

    def __init__(self, rows: list[QuestionCandidate]) -> None:
        self.rows = list(rows)

    def scalars(self, statement) -> list[QuestionCandidate]:
        """返回预置的候选行列表。"""
        return list(self.rows)


def _candidate(
    stem_text: str,
    *,
    source_order: int = 1,
    status: CandidateStatus = CandidateStatus.review_required,
) -> QuestionCandidate:
    return QuestionCandidate(
        import_job_id=uuid.uuid4(),
        source_order=source_order,
        question_type=QuestionType.subjective,
        stem_text=stem_text,
        content_fingerprint=uuid.uuid4().hex,
        status=status,
    )


def _job() -> ImportJob:
    return ImportJob(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.embedding,
        stage_states={
            "extracting_questions": {"status": "succeeded"},
            "embedding": {"status": "running", "attempt_token": ATTEMPT_TOKEN},
        },
        stage_outputs={},
    )


def _attempt(job: ImportJob, candidates: list[QuestionCandidate]) -> _Attempt:
    return _Attempt(
        job_id=job.id,
        token=ATTEMPT_TOKEN,
        candidates=tuple(
            embedding_stage._candidate_snapshot(candidate) for candidate in candidates
        ),
        binding=SimpleNamespace(
            snapshot=SimpleNamespace(embedding_version="question-v1"),
            client_config=None,
        ),
    )


def _install_memory_db(
    monkeypatch: pytest.MonkeyPatch,
    session: _MemorySession,
    *,
    written: list[dict],
) -> None:
    monkeypatch.setattr(
        embedding_stage, "_locked_job", lambda db, job_id: session.lock_job()
    )
    monkeypatch.setattr(
        embedding_stage, "_candidate_rows", lambda db, job_id: list(session.candidates)
    )

    def upsert(db, candidates, vectors, snapshot):
        for candidate, vector in zip(candidates, vectors, strict=True):
            # 与真实 upsert 一致：content_hash 取自当前候选行，向量来自本次响应。
            written.append(
                {
                    "candidate_id": candidate.id,
                    "content_hash": embedding_content_hash(_candidate_content(candidate)),
                    "vector": vector,
                    "embedding_version": snapshot.embedding_version,
                }
            )

    monkeypatch.setattr(embedding_stage, "upsert_candidate_embeddings", upsert)


def test_attempt_records_content_summary_of_the_requested_text():
    """确认尝试记录的内容摘要与请求文本一致，正文变化会改变摘要哈希。"""
    candidate = _candidate(OLD_STEM)
    snapshot = embedding_stage._candidate_snapshot(candidate)

    assert snapshot.content_hash == embedding_content_hash(_candidate_content(candidate))

    candidate.stem_text = NEW_STEM
    changed = embedding_stage._candidate_snapshot(candidate)

    assert changed.content_hash != snapshot.content_hash


def test_edited_stem_during_embedding_never_binds_old_vector(monkeypatch):
    """确认向量请求期间题干被改写时不绑定旧向量，任务置失败并写审计。"""
    candidate = _candidate(OLD_STEM)
    job = _job()
    session = _MemorySession(job=job, candidates=[candidate])
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    attempt = _attempt(job, [candidate])
    request_texts: list[str] = []

    class EditingClient:
        def __init__(self, config):
            assert config is None

        async def embed(self, texts, *, cancel_requested, heartbeat):
            # 模型调用期间不能持锁，审核线程才能照常 PATCH 题干。
            assert session.lock_held is False
            request_texts.extend(texts)
            candidate.stem_text = NEW_STEM
            candidate.content_fingerprint = uuid.uuid4().hex
            candidate.embedding_status = "stale"
            return [OLD_VECTOR]

    monkeypatch.setattr(embedding_stage, "_claim", lambda db, job_id: attempt)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=EditingClient)

    snapshot = attempt.candidates[0]
    assert request_texts == [build_embedding_text(snapshot.content)]
    assert embedding_content_hash(_candidate_content(candidate)) != snapshot.content_hash
    assert raised.value.code == "EMBEDDING_CANDIDATES_CHANGED"
    assert raised.value.retryable is False
    # 旧向量既没有落库，也没有把候选标成 succeeded。
    assert written == []
    assert candidate.embedding_status == "stale"
    assert job.stage_states["embedding"]["status"] == "failed"
    assert job.stage_states["embedding"]["error"]["code"] == "EMBEDDING_CANDIDATES_CHANGED"
    assert job.current_stage is ImportJobStage.embedding
    assert job.status is ImportJobStatus.failed
    assert [row.action for row in session.audits] == ["import.embedding_failed"]


def test_superseded_candidate_during_embedding_never_publishes(monkeypatch):
    """确认候选在请求期间被替换时不发布任何向量，报 EMBEDDING_CANDIDATES_CHANGED。"""
    candidate = _candidate(OLD_STEM)
    job = _job()
    session = _MemorySession(job=job, candidates=[candidate])
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    attempt = _attempt(job, [candidate])

    class SupersedingClient:
        def __init__(self, config):
            pass

        async def embed(self, texts, *, cancel_requested, heartbeat):
            candidate.status = CandidateStatus.superseded
            candidate.source_order = SUPERSEDED_SOURCE_ORDER_BASE
            return [OLD_VECTOR]

    monkeypatch.setattr(embedding_stage, "_claim", lambda db, job_id: attempt)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=SupersedingClient)

    # 正文没变，作废的依据是候选已不是当前有效结果。
    assert embedding_content_hash(_candidate_content(candidate)) == attempt.candidates[0].content_hash
    assert raised.value.code == "EMBEDDING_CANDIDATES_CHANGED"
    assert written == []
    assert candidate.embedding_status is None
    assert job.stage_states["embedding"]["status"] == "failed"


def test_unchanged_candidate_still_publishes_the_recorded_vector(monkeypatch):
    """确认候选未变化时按记录的向量正常发布并推进到去重阶段。"""
    candidate = _candidate(OLD_STEM)
    job = _job()
    session = _MemorySession(job=job, candidates=[candidate])
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    attempt = _attempt(job, [candidate])

    class SteadyClient:
        def __init__(self, config):
            pass

        async def embed(self, texts, *, cancel_requested, heartbeat):
            return [OLD_VECTOR]

    monkeypatch.setattr(embedding_stage, "_claim", lambda db, job_id: attempt)

    published = run_embedding(session, job.id, client_factory=SteadyClient)

    assert published == [candidate]
    assert attempt.candidates[0].content_hash == embedding_content_hash(
        _candidate_content(candidate)
    )
    assert written == [
        {
            "candidate_id": candidate.id,
            "content_hash": attempt.candidates[0].content_hash,
            "vector": OLD_VECTOR,
            "embedding_version": "question-v1",
        }
    ]
    assert candidate.embedding_status == "succeeded"
    assert job.stage_states["embedding"]["status"] == "succeeded"
    assert job.current_stage is ImportJobStage.deduplicating
    assert [row.action for row in session.audits] == ["import.embedding_succeeded"]


def test_cancel_during_embedding_never_writes_the_returned_vectors(monkeypatch):
    """确认请求期间取消时不写入返回的向量，任务置取消并写审计。"""
    candidate = _candidate(OLD_STEM)
    job = _job()
    session = _MemorySession(job=job, candidates=[candidate])
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    attempt = _attempt(job, [candidate])

    class CancellingClient:
        def __init__(self, config):
            pass

        async def embed(self, texts, *, cancel_requested, heartbeat):
            job.cancel_requested = True
            return [OLD_VECTOR]

    monkeypatch.setattr(embedding_stage, "_claim", lambda db, job_id: attempt)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=CancellingClient)

    assert raised.value.code == "EMBEDDING_CANCELLED"
    assert written == []
    assert candidate.embedding_status is None
    assert job.status is ImportJobStatus.cancelled
    assert job.stage_states["embedding"]["status"] == "cancelled"
    assert [row.action for row in session.audits] == ["import.embedding_cancelled"]


def test_embedding_batch_keeps_only_active_candidates():
    """重开裁剪留下的历史 superseded 候选不进本批向量。"""

    history = _candidate(
        OLD_STEM,
        source_order=SUPERSEDED_SOURCE_ORDER_BASE,
        status=CandidateStatus.superseded,
    )
    current = _candidate(OLD_STEM, source_order=1)
    session = _RowsSession([history, current])

    assert embedding_stage._candidate_rows(session, current.import_job_id) == [current]


def test_superseded_history_never_blocks_new_candidate_vectors(monkeypatch):
    """历史 superseded 候选既不进请求，也不阻止新候选的向量落库。

    写回复核拿到的仍是含历史 superseded 候选的整批行（``_install_memory_db`` 按
    会话里的候选返回），只有请求里的候选自己变化才作废这批向量。
    """

    history = _candidate(
        OLD_STEM,
        source_order=SUPERSEDED_SOURCE_ORDER_BASE,
        status=CandidateStatus.superseded,
    )
    current = _candidate(NEW_STEM, source_order=1)
    job = _job()
    session = _MemorySession(job=job, candidates=[history, current])
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    attempt = _attempt(job, [current])
    request_texts: list[str] = []

    class SteadyClient:
        def __init__(self, config):
            assert config is None

        async def embed(self, texts, *, cancel_requested, heartbeat):
            request_texts.extend(texts)
            return [OLD_VECTOR]

    monkeypatch.setattr(embedding_stage, "_claim", lambda db, job_id: attempt)

    published = run_embedding(session, job.id, client_factory=SteadyClient)

    assert request_texts == [build_embedding_text(attempt.candidates[0].content)]
    assert published == [current]
    assert written == [
        {
            "candidate_id": current.id,
            "content_hash": attempt.candidates[0].content_hash,
            "vector": OLD_VECTOR,
            "embedding_version": "question-v1",
        }
    ]
    # 历史候选既没有被写向量，也没有被标成 succeeded。
    assert history.embedding_status is None
    assert current.embedding_status == "succeeded"
    assert job.stage_states["embedding"]["status"] == "succeeded"
    assert job.stage_states["embedding"]["candidate_count"] == 1
    assert job.current_stage is ImportJobStage.deduplicating
    assert [row.action for row in session.audits] == ["import.embedding_succeeded"]


@pytest.mark.parametrize("stage_pointer", ["awaiting_region_review", "stale_embedding"])
def test_reopened_region_review_late_claim_never_fails_the_job(monkeypatch, stage_pointer):
    """重开裁剪后迟到的领取放弃执行，不把任务改写成 failed/embedding。

    ``awaiting_region_review`` 是重开后的真实阶段指针；``stale_embedding`` 是调度器
    读到的旧指针，此时只能靠重开留下的标记判断本次领取已经迟到。
    """

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = (
        ImportJobStage.awaiting_region_review
        if stage_pointer == "awaiting_region_review"
        else ImportJobStage.embedding
    )
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    job.stage_states = {
        "extracting_questions": {
            "status": "superseded",
            "applicable": False,
            "superseded_reason": "region_review_reopened",
        },
        "embedding": {
            "status": "superseded",
            "applicable": False,
            "attempt_token": "reopened-token",
            "superseded_reason": "region_review_reopened",
        },
    }
    job.stage_outputs = {
        "regions": {"revision": 4, "bundles": {"active": False, "confirmed_revision": None}}
    }
    status_before, stage_before = job.status, job.current_stage
    session = _MemorySession(job=job, candidates=[candidate])
    _install_memory_db(monkeypatch, session, written=[])
    client_calls: list[object] = []

    class LateClient:
        def __init__(self, config):
            client_calls.append(config)

    with pytest.raises(ImportStageSuperseded) as raised:
        run_embedding(session, job.id, client_factory=LateClient)

    assert raised.value.code == "EMBEDDING_STAGE_NOT_APPLICABLE"
    assert raised.value.retryable is False
    # 迟到的领取没有发起模型调用，也没有领取阶段。
    assert client_calls == []
    assert job.status is status_before
    assert job.current_stage is stage_before
    assert job.stage_states["embedding"]["status"] == "superseded"
    assert "error" not in job.stage_states["embedding"]
    assert job.error_code is None
    assert session.audits == []
    assert session.flushes == 0


def _install_unavailable_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    """让 _claim 走到“当前向量配置不可用”：绑定解析失败仍在领取锁内收尾。"""

    snapshot = SimpleNamespace(
        to_stage_state=lambda: {"binding_id": "binding-1", "embedding_version": "question-v1"}
    )
    monkeypatch.setattr(
        embedding_stage, "active_embedding_snapshot", lambda db, *, for_update=False: snapshot
    )

    def unavailable(db, *, saved_snapshot):
        raise EmbeddingRepositoryError(
            "active embedding binding is unavailable",
            code="EMBEDDING_BINDING_UNAVAILABLE",
            retryable=True,
        )

    monkeypatch.setattr(embedding_stage, "resolve_embedding_binding", unavailable)


def _reopen_region_review(job: ImportJob) -> None:
    """用户重开裁剪的**状态替身**：只复刻 reopen_regions 成功提交后写入的字段。

    ``region_review_v2.reopen_regions``（448-452 行）在撤销下游身份后把任务退回
    ``awaiting_region_review``，清空 ``error_code``/``error_detail``，但**不清**
    ``finished_at``；下游 embedding 状态换 ``attempt_token``、清 ``attempt_owner``
    与 ``attempt_expires_at`` 并标 superseded。这里不调用真实控制 API、不模拟 PG
    事务，只用于“失败提交之后用户才动作”的状态替身，不宣称真实 reopen 已验。
    """

    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    job.error_code = None
    job.error_detail = None
    states = dict(job.stage_states or {})
    states["extracting_questions"] = {
        "status": "superseded",
        "applicable": False,
        "superseded_reason": "region_review_reopened",
    }
    states["embedding"] = {
        "status": "superseded",
        "applicable": False,
        "attempt_token": "reopened-token",
        "attempt_owner": None,
        "attempt_expires_at": None,
        "superseded_reason": "region_review_reopened",
    }
    job.stage_states = states
    job.stage_outputs = {
        "regions": {"revision": 4, "bundles": {"active": False, "confirmed_revision": None}}
    }


def _job_state(job: ImportJob) -> dict:
    """冻结一份可比较的任务快照，避免共享可变 JSON 引用。"""

    return {
        "status": job.status,
        "stage": job.current_stage,
        "cancel_requested": job.cancel_requested,
        "error_code": job.error_code,
        "error_detail": copy.deepcopy(job.error_detail),
        "finished_at": job.finished_at,
        "stage_inputs": copy.deepcopy(job.stage_inputs),
        "stage_states": copy.deepcopy(job.stage_states),
        "stage_outputs": copy.deepcopy(job.stage_outputs),
    }


def test_binding_failure_commits_inside_the_claim_lock(monkeypatch):
    """绑定不可用时失败在领取锁内提交，提交后旧执行器不再写任何东西。

    真实时序（embed._claim -> _fail_claim -> _mark_failed -> commit）：
    只加一次领取锁；失败与审计在同一事务提交，随后 run_embedding 才回滚会话。
    """

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    session = _MemorySession(job=job, candidates=[candidate])
    committed: dict[str, object] = {}
    releases: list[tuple[str, bool]] = []

    def on_commit(session_: _MemorySession, held: bool) -> None:
        committed.update(
            held=held,
            state=_job_state(job),
            audits=[row.action for row in session_.audits],
            flushes=session_.flushes,
            commits=session_.commits,
        )

    def on_rollback(session_: _MemorySession, held: bool) -> None:
        releases.append(("rollback", held))
        committed["rolled_back_after_commit"] = session_.commits == 1

    session.on_commit_release = on_commit
    session.on_rollback_release = on_rollback
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    _install_unavailable_binding(monkeypatch)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=pytest.fail)

    # 领取只加一次锁，失败在仍持锁时提交。
    assert session.lock_calls == 1
    assert committed["held"] is True
    assert committed["commits"] == 1
    assert committed["flushes"] == 1
    assert committed["audits"] == ["import.embedding_failed"]
    state = committed["state"]
    assert state["status"] is ImportJobStatus.failed
    assert state["stage"] is ImportJobStage.embedding
    # 未设置时 SQLAlchemy 默认值不落在瞬时实例上，按“未请求取消”断言。
    assert not state["cancel_requested"]
    assert state["error_code"] == "EMBEDDING_BINDING_UNAVAILABLE"
    assert state["error_detail"] == {
        "message": "active embedding binding is unavailable",
        "retryable": True,
    }
    assert state["finished_at"] is not None
    # 绑定解析失败发生在写回配置快照之前：失败事务不得提交 binding 快照。
    assert state["stage_states"]["embedding"].get("binding_snapshot") is None
    assert state["stage_inputs"].get("embedding_binding_snapshot") is None
    assert releases == [("rollback", False)]
    assert committed["rolled_back_after_commit"] is True
    assert raised.value.code == "EMBEDDING_BINDING_UNAVAILABLE"
    assert raised.value.retryable is True
    # 没有模型调用，也没有向量写入；提交后旧执行器没有再 flush/commit/audit。
    assert written == []
    assert session.flushes == 1
    assert session.commits == 1
    assert [row.action for row in session.audits] == ["import.embedding_failed"]


@pytest.mark.parametrize(
    "user_action",
    [
        pytest.param("reopened", id="reopened"),
        pytest.param("terminal-cancel-noop", id="terminal-cancel-noop"),
    ],
)
def test_user_action_after_failure_commit_never_rewrites_the_failure(
    monkeypatch, user_action
):
    """失败提交之后用户才动作：重开按真实字段重写，终态取消按真实 API 为 no-op。

    ``reopen_regions`` 成功提交后任务退回 ``awaiting_region_review``、清空
    ``error_code``/``error_detail``、保留 ``finished_at``，并撤销下游身份；这里用
    同一组字段做状态替身，不冒充真实控制 API 或 PG 事务。终态（failed）上的
    ``control.cancel_job`` 原样返回、不写任何字段，故 no-op 分支只断言已提交的
    失败快照完全不变。
    """

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    session = _MemorySession(job=job, candidates=[candidate])
    committed: dict[str, object] = {}

    def on_commit(session_: _MemorySession, held: bool) -> None:
        committed.update(
            held=held,
            state=_job_state(job),
            audits=[row.action for row in session_.audits],
            flushes=session_.flushes,
            commits=session_.commits,
        )

    def on_rollback(session_: _MemorySession, held: bool) -> None:
        # 失败已提交、领取锁已释放；用户的新事务此时才落地。
        committed["before_user_action"] = _job_state(job)
        if user_action == "reopened":
            _reopen_region_review(job)
        committed["after_user_action"] = _job_state(job)

    session.on_commit_release = on_commit
    session.on_rollback_release = on_rollback
    written: list[dict] = []
    _install_memory_db(monkeypatch, session, written=written)
    _install_unavailable_binding(monkeypatch)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=pytest.fail)

    assert raised.value.code == "EMBEDDING_BINDING_UNAVAILABLE"
    assert committed["held"] is True
    # 失败快照在用户动作之前就已固定。
    assert committed["before_user_action"] == committed["state"]
    assert committed["state"]["status"] is ImportJobStatus.failed
    assert committed["state"]["error_code"] == "EMBEDDING_BINDING_UNAVAILABLE"
    assert committed["state"]["finished_at"] is not None

    if user_action == "reopened":
        # 真实 reopen_regions 提交后的字段：退回待审、清两处错误、保完成时间、
        # 下游身份全部撤销。
        assert job.status is ImportJobStatus.awaiting_region_review
        assert job.current_stage is ImportJobStage.awaiting_region_review
        assert job.error_code is None
        assert job.error_detail is None
        assert job.finished_at == committed["state"]["finished_at"]
        assert job.stage_states["extracting_questions"]["status"] == "superseded"
        embedding_state = job.stage_states["embedding"]
        assert embedding_state["status"] == "superseded"
        assert embedding_state["attempt_token"] != ATTEMPT_TOKEN
        assert embedding_state["attempt_owner"] is None
        assert embedding_state["attempt_expires_at"] is None
        assert "binding_snapshot" not in embedding_state
        assert job.stage_outputs["regions"]["bundles"]["active"] is False
    else:
        # 终态取消 no-op：状态、错误、完成时间与阶段快照全部原样。
        assert _job_state(job) == committed["state"]

    # 旧执行器在用户动作之后不得再写：逐字段等于用户动作后的快照。
    assert _job_state(job) == committed["after_user_action"]

    # 旧执行器在用户动作之后没有再写：审计、flush、commit 计数不变。
    assert written == []
    assert [row.action for row in session.audits] == committed["audits"]
    assert session.flushes == committed["flushes"] == 1
    assert session.commits == committed["commits"] == 1


def test_cancel_requested_before_claim_cancels_without_model_or_binding_snapshot(
    monkeypatch,
):
    """running 状态下已请求取消：按阶段取消分类收尾，不发模型、不写绑定快照。"""

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    job.cancel_requested = True
    session = _MemorySession(job=job, candidates=[candidate])
    written: list[dict] = []
    client_calls: list[object] = []

    class NeverClient:
        def __init__(self, config):
            client_calls.append(config)

    _install_memory_db(monkeypatch, session, written=written)
    _install_unavailable_binding(monkeypatch)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=NeverClient)

    assert raised.value.code == "EMBEDDING_CANCELLED"
    assert raised.value.retryable is False
    assert client_calls == []
    assert written == []
    assert session.lock_calls == 1
    assert job.status is ImportJobStatus.cancelled
    assert job.current_stage is ImportJobStage.embedding
    assert job.stage_states["embedding"]["status"] == "cancelled"
    assert job.stage_states["embedding"]["error"]["code"] == "EMBEDDING_CANCELLED"
    assert "binding_snapshot" not in job.stage_states["embedding"]
    assert job.stage_inputs.get("embedding_binding_snapshot") is None
    assert [row.action for row in session.audits] == ["import.embedding_cancelled"]


def test_terminal_cancel_before_claim_is_quietly_abandoned(monkeypatch):
    """已提交的终态取消：迟到领取静默放弃，不发模型、不写绑定失败。"""

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    job.status = ImportJobStatus.cancelled
    job.finished_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    status_before, stage_before = job.status, job.current_stage
    session = _MemorySession(job=job, candidates=[candidate])
    written: list[dict] = []
    client_calls: list[object] = []

    class NeverClient:
        def __init__(self, config):
            client_calls.append(config)

    _install_memory_db(monkeypatch, session, written=written)
    _install_unavailable_binding(monkeypatch)

    with pytest.raises(ImportStageSuperseded) as raised:
        run_embedding(session, job.id, client_factory=NeverClient)

    assert raised.value.code == "EMBEDDING_STAGE_NOT_APPLICABLE"
    assert raised.value.retryable is False
    assert client_calls == []
    assert written == []
    assert job.status is status_before
    assert job.current_stage is stage_before
    assert job.finished_at == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert job.error_code is None
    assert "error" not in job.stage_states["embedding"]
    assert session.audits == []
    assert session.flushes == 0


def test_binding_failure_still_fails_a_current_embedding_attempt(monkeypatch):
    """绑定缺失且任务仍停在本次 embedding 时，失败照旧落库。"""

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    session = _MemorySession(job=job, candidates=[candidate])
    _install_memory_db(monkeypatch, session, written=[])
    _install_unavailable_binding(monkeypatch)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=pytest.fail)

    assert raised.value.code == "EMBEDDING_BINDING_UNAVAILABLE"
    assert raised.value.retryable is True
    assert job.status is ImportJobStatus.failed
    assert job.current_stage is ImportJobStage.embedding
    assert job.stage_states["embedding"]["status"] == "failed"
    assert job.stage_states["embedding"]["error"]["code"] == "EMBEDDING_BINDING_UNAVAILABLE"
    assert job.error_code == "EMBEDDING_BINDING_UNAVAILABLE"
    assert job.finished_at is not None
    assert [row.action for row in session.audits] == ["import.embedding_failed"]
    assert session.flushes == 1
    assert session.lock_held is False
