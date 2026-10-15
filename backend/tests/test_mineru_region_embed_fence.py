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
    """只承接事务与审计写入的会话替身：用来断言“什么都没有落库”。"""

    def __init__(
        self,
        *,
        job: ImportJob,
        candidates: list[QuestionCandidate],
        on_lock_released=None,
    ) -> None:
        self.job = job
        self.candidates = list(candidates)
        self.commits = 0
        self.rollbacks = 0
        self.flushes = 0
        self.audits: list[object] = []
        self.lock_held = False
        self.lock_calls = 0
        # 回滚即释放锁：这里正是“_claim 放弃领取之后、失败写回之前”的窗口。
        self.on_lock_released = on_lock_released

    def lock_job(self) -> ImportJob:
        """加锁并返回任务，记录加锁次数。"""
        self.lock_held = True
        self.lock_calls += 1
        return self.job

    def rollback(self) -> None:
        """释放锁、累加回滚次数并触发锁释放回调。"""
        self.lock_held = False
        self.rollbacks += 1
        if self.on_lock_released is not None:
            self.on_lock_released(self.rollbacks)

    def commit(self) -> None:
        """释放锁并累加提交次数。"""
        self.lock_held = False
        self.commits += 1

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
    """让 _claim 走到“当前向量配置不可用”：这是领取失败前会回滚释放锁的路径。"""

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
    """用户在锁外重开裁剪：撤销确认材料并把阶段指针退回裁剪审核。"""

    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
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
        "superseded_reason": "region_review_reopened",
    }
    job.stage_states = states
    job.stage_outputs = {
        "regions": {"revision": 4, "bundles": {"active": False, "confirmed_revision": None}}
    }


def _cancel_job(job: ImportJob) -> None:
    """用户在锁外取消：取消流程写下的终态与完成时间必须原样保留。"""

    job.cancel_requested = True
    job.status = ImportJobStatus.cancelled
    job.finished_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    # 取消不改写阶段状态：留下的是本次领取之前已提交的那份（领取只回滚，没提交）。
    states = dict(job.stage_states or {})
    states["embedding"] = {
        "status": "failed",
        "attempt_token": ATTEMPT_TOKEN,
        "error": {"code": "EMBEDDING_PROVIDER_UNAVAILABLE", "retryable": True},
    }
    job.stage_states = states


@pytest.mark.parametrize(
    "user_action",
    [
        pytest.param(_reopen_region_review, id="reopened"),
        pytest.param(_cancel_job, id="cancelled"),
    ],
)
def test_binding_failure_after_lock_release_never_overwrites_the_user_action(
    monkeypatch, user_action
):
    """绑定不可用回滚释放锁后，用户重开裁剪或取消的结果不能被失败处理器覆盖。

    领取在释放锁之后才抛出绑定错误；失败处理器重新加锁时必须重读当前任务：
    只有仍停在本次 embedding 且未被取消/重开才允许写 failed，否则会把
    awaiting_region_review / cancelled 覆盖成 failed/embedding。
    """

    candidate = _candidate(OLD_STEM)
    job = _job()
    job.stage_inputs = {"pipeline_version": PIPELINE_MINERU_REGION}
    session = _MemorySession(job=job, candidates=[candidate])
    observed: dict[str, object] = {}

    def user_acts(rollback_count: int) -> None:
        # 第一次回滚就是 _claim 释放锁那一次；用户随后提交自己的改动。
        if rollback_count != 1:
            return
        assert session.lock_held is False
        user_action(job)
        observed.update(
            rollback_count=rollback_count,
            status=job.status,
            stage=job.current_stage,
            states=copy.deepcopy(job.stage_states),
            finished_at=job.finished_at,
        )

    session.on_lock_released = user_acts
    _install_memory_db(monkeypatch, session, written=[])
    _install_unavailable_binding(monkeypatch)

    with pytest.raises(ImportStageError) as raised:
        run_embedding(session, job.id, client_factory=pytest.fail)

    assert raised.value.code == "EMBEDDING_BINDING_UNAVAILABLE"
    assert raised.value.retryable is True
    # 失败处理器确实重新加锁重读了任务，才看到用户在锁外写下的状态。
    assert observed["rollback_count"] == 1
    assert session.lock_calls == 2
    assert job.status is observed["status"]
    assert job.status is not ImportJobStatus.failed
    assert job.current_stage is observed["stage"]
    assert job.stage_states == observed["states"]
    assert job.stage_states["embedding"].get("error", {}).get("code") != "EMBEDDING_BINDING_UNAVAILABLE"
    assert job.finished_at == observed["finished_at"]
    assert job.error_code is None
    assert job.error_detail is None
    assert session.audits == []
    assert session.flushes == 0
    assert session.lock_held is False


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
