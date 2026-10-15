"""显式重审的下游管线集成：向量复用、保护候选与 manifest 准入。

本文件只覆盖 B 侧下游（embedding 选择集、routing 写集合、manifest 准入与批次同步），
准入/计数/幂等与冻结输入的完整验收在 ``test_ai_review_recovery.py``；
审核执行器的重试与预算在 ``test_ai_review_retry.py``。

关键前置（均为真实代码路径，不是把逻辑 mock 成返回值）：
- ``app/services/imports/stages/embed.py:92`` 的 ``run_embedding`` 入口会先调
  ``run_ai_review``，所以进入向量阶段前必须已用注入 reviewer 的真实审核把本轮跑完，
  否则会走真实网络。
- ``app/services/imports/stages/embed.py:223-226`` 的 recovery 分支要求
  ``stage_inputs["embedding_binding_snapshot"]`` 已冻结；该快照由首次普通
  ``run_embedding`` 经 ``replace_embedding_binding_snapshot`` 落盘。因此先在审核
  未启用的任务上跑一次普通向量化，再冻结审核绑定。
- ``app/services/imports/stages/embed.py:360-367`` 的 ``_vector_content`` 只含
  题型/题干/选项/公式，不含答案与解析；所以「审核补全答案」不改变向量正文，
  这正是零调用复用的成立基础。
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    ImportBatch,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.imports.ai_review import run_ai_review
from app.services.imports.ai_review_recovery import (
    recovery_candidate_ids,
    recovery_route_candidates,
)
from app.services.imports.batch_execution import sync_item_from_job
from app.services.imports.stages.embed import run_embedding
from app.services.questions.embedding_text import embedding_content_hash
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_ai_review_engine import (  # noqa: F401 — sessions 是 pytest fixture
    _FakeEmbeddingClient,
    _confirmed_candidates,
    _review_response,
    _seed_review_binding,
    sessions,
)
from tests.test_ai_review_recovery import (  # noqa: F401 — 复用既有夹具
    _build_recoverable,
    _mark_embedding_failed,
    _marker,
    _submit,
)

# 技术失败注入：OSError 经 ai_review._call_failure 映射为 ai_review_call_failed。
TRANSPORT_FAILURE = OSError("injected transport failure")


def _transport_failure(_request):
    raise TRANSPORT_FAILURE


def _fill_answer(request):
    return _review_response(request, generated_answer="42", generated_solution="因为 6×7=42")


# ------------------------------------------------------------------ 测试替身


class _CountingEmbeddingClient(_FakeEmbeddingClient):
    """离线向量替身：不联网，记录调用次数与每次请求的输入文本。"""

    def __init__(self, config):
        super().__init__(config)
        self.embed_calls = 0
        self.inputs: list[list[str]] = []

    async def embed(self, inputs, **kwargs):
        self.embed_calls += 1
        self.inputs.append(list(inputs))
        return await super().embed(inputs, **kwargs)


def _counting_factory():
    """返回 (已创建客户端列表, 工厂)；实例数即「是否真的调用了向量服务」。"""

    created: list[_CountingEmbeddingClient] = []

    def factory(config):
        client = _CountingEmbeddingClient(config)
        created.append(client)
        return client

    return created, factory


# ------------------------------------------------------------------ 数据准备


def _prepare_recoverable_with_vectors(session, tmp_path, monkeypatch):
    """建立「已有冻结向量 + 技术失败待重审」的真实任务。

    刻意按此顺序：先在不启用审核时跑一次普通向量化（冻结 embedding 快照并写入
    真实向量行），再冻结审核绑定并注入技术失败，最后提交显式重审。
    返回 (job_id, 候选行, 向量行快照, 冻结的 embedding_version)。
    """

    _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
    job = session.get(ImportJob, job_id, populate_existing=True)

    # 审核尚未启用：run_embedding 内部的 run_ai_review 原样跳过，不会触碰网络。
    assert "ai_review" not in (job.stage_inputs or {})
    run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
    session.expire_all()

    job = session.get(ImportJob, job_id, populate_existing=True)
    frozen_version = dict(job.stage_inputs["embedding_binding_snapshot"])["embedding_version"]
    candidate_ids = [row.id for row in candidates]
    rows = _embeddings_for(session, candidate_ids)
    assert len(rows) == len(candidate_ids) == 2

    _seed_review_binding(session, session.get(ImportJob, job_id))
    job = session.get(ImportJob, job_id, populate_existing=True)
    job.status = ImportJobStatus.running
    job.current_stage = ImportJobStage.embedding
    session.commit()

    run_ai_review(session, job_id, reviewer=_transport_failure)
    _mark_embedding_failed(session, job_id)
    return job_id, candidates, rows, frozen_version


def _embeddings_for(session, candidate_ids):
    return {
        row.candidate_id: (row.embedding_version, row.content_hash, list(row.embedding))
        for row in session.scalars(
            select(QuestionEmbedding).where(QuestionEmbedding.candidate_id.in_(list(candidate_ids)))
        ).all()
    }


def _submit_recovery(job_id, operation=None):
    return asyncio.run(_submit(job_id, operation or uuid.uuid4()))


def _reload(session, job_id):
    session.expire_all()
    return session.get(ImportJob, job_id, populate_existing=True)


# ------------------------------------------------------- 向量复用：真实调用计数


def test_recovery_reuses_vectors_without_any_embedding_call(sessions, tmp_path, monkeypatch):
    """审核补全答案后正文未变：已有同 content_hash/冻结命名空间向量时零调用。"""

    with sessions() as session:
        job_id, candidates, before_rows, frozen_version = _prepare_recoverable_with_vectors(
            session, tmp_path, monkeypatch
        )
        _job, dispatch = _submit_recovery(job_id)
        assert dispatch is True
        assert recovery_candidate_ids(_reload(session, job_id)) == frozenset(
            row.id for row in candidates
        )

        # 显式重审先跑完审核（补答案与解析），之后才进入向量阶段。
        seen: list[dict] = []

        def reviewer(request):
            seen.append(request)
            return _fill_answer(request)

        run_ai_review(session, job_id, reviewer=reviewer)
        assert len(seen) == 2, "本轮重审只覆盖被选中的技术失败题"

        created, factory = _counting_factory()
        run_embedding(session, job_id, client_factory=factory)

        # 正文（题型/题干/选项/公式）未变，冻结命名空间与 content_hash 全匹配，
        # 缺失子集为空 → 不实例化也不调用向量客户端。
        assert created == [], "已有可用向量时不得实例化向量客户端"
        assert _reload(session, job_id).current_stage is ImportJobStage.deduplicating

        after_rows = _embeddings_for(session, [row.id for row in candidates])
        assert after_rows == before_rows, "复用不得重写既有向量行"
        for _candidate_id, (row_version, _content_hash, _vector) in after_rows.items():
            assert row_version == frozen_version

        # 审核确实改了候选的答案字段，向量正文摘要却保持稳定。
        session.expire_all()
        assert [session.get(QuestionCandidate, row.id).answer_text for row in candidates] == [
            "42", "42",
        ]


def test_recovery_embeds_only_the_missing_subset(sessions, tmp_path, monkeypatch):
    """只有缺失向量的候选进入请求：调用计数与输入文本按真实子集断言。"""

    with sessions() as session:
        job_id, candidates, before_rows, _version = _prepare_recoverable_with_vectors(
            session, tmp_path, monkeypatch
        )
        missing, kept = candidates[0].id, candidates[1].id
        _submit_recovery(job_id)
        run_ai_review(session, job_id, reviewer=_fill_answer)

        session.execute(
            QuestionEmbedding.__table__.delete().where(QuestionEmbedding.candidate_id == missing)
        )
        session.commit()

        created, factory = _counting_factory()
        run_embedding(session, job_id, client_factory=factory)

        assert len(created) == 1, "缺失子集非空时只实例化一次客户端"
        assert created[0].embed_calls == 1
        assert [len(batch) for batch in created[0].inputs] == [1], "只为缺失的那一题生成向量"

        after = _embeddings_for(session, [missing, kept])
        assert set(after) == {missing, kept}
        assert after[kept] == before_rows[kept], "已命中的候选向量不得被重写"


def test_recovery_reembeds_only_content_changed_candidates(sessions, tmp_path, monkeypatch):
    """陈旧向量（内容摘要不符）只重算该题，其余沿用既有向量。"""

    with sessions() as session:
        job_id, candidates, before_rows, _version = _prepare_recoverable_with_vectors(
            session, tmp_path, monkeypatch
        )
        stale, untouched = candidates[0].id, candidates[1].id
        _submit_recovery(job_id)
        run_ai_review(session, job_id, reviewer=_fill_answer)

        # 把该题已落库向量的 content_hash 改成指向旧正文的摘要。不改候选正文本身：
        # 人工触碰候选会进入保护集合，那样测的就不是「摘要陈旧」这条路径了。
        row = session.get(QuestionCandidate, stale)
        current_hash = embedding_content_hash({
            "question_type": row.question_type.value,
            "stem_text": row.stem_text,
            "options_json": row.options_json,
            "formulas": row.formulas,
        })
        session.execute(
            QuestionEmbedding.__table__.update()
            .where(QuestionEmbedding.candidate_id == stale)
            .values(content_hash="0" * 64)
        )
        session.commit()
        assert _embeddings_for(session, [stale])[stale][1] == "0" * 64

        created, factory = _counting_factory()
        run_embedding(session, job_id, client_factory=factory)

        assert len(created) == 1
        assert created[0].embed_calls == 1
        assert [len(batch) for batch in created[0].inputs] == [1], "只重算摘要不符的那一题"

        after = _embeddings_for(session, [stale, untouched])
        assert after[untouched] == before_rows[untouched], "未变更的候选向量保持原样"
        assert after[stale][1] == current_hash, "重算后落库摘要与当前正文一致"
        # 该题确实被重写：陈旧摘要 "0"*64 已被真实摘要替换。这里不对向量内容做断言，
        # 因为向量替身按「输入在批次中的位置」生成固定向量（第 0 条恒为 e0），单题
        # 重算得到的向量与它作为批次首条时的旧向量相同，比较向量只会锁死替身实现。
        assert after[stale][1] != "0" * 64
        assert after[stale][0] == before_rows[stale][0], "重算沿用冻结的向量命名空间"


# ------------------------------------------------------------- 保护候选与选择集


def test_published_and_protected_candidates_stay_out_of_the_recovery_scope(
    sessions, tmp_path, monkeypatch
):
    """已发/已批准/人工触碰的候选不进入重审范围，内容、记录与正式关系都不被重写。"""

    with sessions() as session:
        job_id, candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        job = session.get(ImportJob, job_id, populate_existing=True)
        protected, target = candidates[0], candidates[1]

        # 真实发布形态：候选带 published_question_id，并已建立正式 PaperQuestion 关系。
        question = Question(
            question_type=QuestionType.subjective,
            stem_text="已发布题",
            content_fingerprint="0" * 64,
            quality_status=QuestionQuality.active,
            created_by_job_id=job_id,
        )
        session.add(question)
        session.flush()
        evidence = dict(protected.split_evidence)
        evidence["published_question_id"] = str(question.id)
        protected.split_evidence = evidence
        session.add(PaperQuestion(
            paper_id=job.paper_id, question_id=question.id, candidate_id=protected.id,
            source_order=99, question_no="99", linked_by_job_id=job_id,
        ))
        session.commit()

        protected_version = protected.version
        protected_record = dict(dict(protected.split_evidence)["ai_review"])
        relation_ids_before = {
            row.id for row in session.scalars(
                select(PaperQuestion).where(PaperQuestion.paper_id == job.paper_id)
            ).all()
        }

        # 提交只选中未被保护的候选。
        _job, dispatch = _submit_recovery(job_id)
        assert dispatch is True
        marker = _marker(session, job_id)
        assert marker["candidate_ids"] == [str(target.id)]

        # 路由写集合同样排除它（route.py:140 调用的就是本函数）。
        session.expire_all()
        job = session.get(ImportJob, job_id, populate_existing=True)
        all_rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ).all())
        assert [row.id for row in recovery_route_candidates(job, all_rows)] == [target.id]

        # 保护候选的内容、AI 记录与 ORM 版本保持原样，正式关系未被撤销。
        session.expire_all()
        after = session.get(QuestionCandidate, protected.id, populate_existing=True)
        assert after.version == protected_version
        assert dict(after.split_evidence)["ai_review"] == protected_record
        assert dict(after.split_evidence)["published_question_id"] == str(question.id)
        assert {
            row.id for row in session.scalars(
                select(PaperQuestion).where(PaperQuestion.paper_id == job.paper_id)
            ).all()
        } == relation_ids_before
        assert session.get(Question, question.id) is not None


# ------------------------------------------------------------- manifest 准入


def _make_manifest_job(session, job_id, *, item_status, wrong_paper=False, extra_item=False):
    """把任务改成 manifest 初次导入，并建指向它的批次项（可选再加一条无关项）。

    ``paper_id`` 对 ``papers.id`` 有外键，所以「不属于当前试卷」的项必须用真实存在
    的另一张 Paper 行，不能用随机 UUID。
    """

    job = session.get(ImportJob, job_id, populate_existing=True)
    job.job_type = ImportJobType.initial_import
    item_paper_id = job.paper_id
    if wrong_paper:
        other_paper = Paper(
            paper_title="另一张试卷", subject="math", source_provider="local_upload"
        )
        session.add(other_paper)
        session.flush()
        item_paper_id = other_paper.id
    session.add(ImportBatchItem(
        batch_id=job.batch_id,
        paper_id=item_paper_id,
        job_id=job.id,
        source_order=1,
        source_url="https://example.invalid/1",
        status=item_status,
        error_code="EMBEDDING_FAILED" if item_status is ImportBatchItemStatus.failed else None,
    ))
    other_item_id = None
    if extra_item:
        other_paper = Paper(
            paper_title="同批其他项", subject="math", source_provider="local_upload"
        )
        session.add(other_paper)
        session.flush()
        other = ImportBatchItem(
            batch_id=job.batch_id,
            paper_id=other_paper.id,
            job_id=None,
            source_order=2,
            source_url="https://example.invalid/2",
            status=ImportBatchItemStatus.failed,
            error_code="OTHER_ITEM_FAILED",
        )
        session.add(other)
        session.flush()
        other_item_id = other.id
    session.commit()
    return job, other_item_id


def test_manifest_recovery_admits_original_job_without_marking_item_running(
    sessions, tmp_path, monkeypatch
):
    """manifest 恢复：原 job 被 worker 准入，item 不被改成 running，整批不推进。"""

    from app.tasks import batch_tasks, parse_tasks

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        job, _other = _make_manifest_job(
            session, job_id, item_status=ImportBatchItemStatus.failed
        )
        _job, dispatch = _submit_recovery(job_id)
        assert dispatch is True
        marker = _marker(session, job_id)
        item_id = session.scalar(
            select(ImportBatchItem.id).where(ImportBatchItem.job_id == job_id)
        )
        assert marker["manifest_item_id"] == str(item_id)

        engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        admitted: list[str] = []
        advanced: list[str] = []

        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", factory)
        # run_import_job 只记录准入；本用例关心的是准入与批次同步，不是阶段执行。
        monkeypatch.setattr(
            parse_tasks, "run_import_job", lambda db, jid: bool(admitted.append(str(jid))) and False
        )
        monkeypatch.setattr(parse_tasks, "try_dispatch_import_job", lambda jid: None)
        monkeypatch.setattr(batch_tasks, "try_advance_batch", lambda bid: advanced.append(str(bid)))
        try:
            parse_tasks.dispatch_import_job(str(job_id))
            with factory() as check:
                item = check.get(ImportBatchItem, item_id, populate_existing=True)
                assert admitted == [str(job_id)], "原 job 必须被准入执行"
                # 恢复标记让 manifest 任务不必先把 item 改回 running。
                assert item.status is ImportBatchItemStatus.failed
                assert item.error_code == "EMBEDDING_FAILED"
                batch = check.get(ImportBatch, job.batch_id, populate_existing=True)
                assert batch.execution_status.value != "running"
            assert advanced == [], "重审不得推进整批"
        finally:
            engine.dispose()


def test_manifest_sync_updates_only_the_marker_item_and_never_advances(
    sessions, tmp_path, monkeypatch
):
    """批次同步只认 marker 对应项：同批其他项不动，返回值明确不推进整批。"""

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        _job, other_item_id = _make_manifest_job(
            session, job_id, item_status=ImportBatchItemStatus.failed, extra_item=True
        )
        _submit_recovery(job_id)
        job = _reload(session, job_id)
        # 模拟重审下游真正跑到终态：该 item 由 failed 收敛为 awaiting_review。
        job.status = ImportJobStatus.succeeded
        session.commit()

        batch_id, should_advance = sync_item_from_job(session, job)
        session.commit()

        assert batch_id == job.batch_id
        assert should_advance is False, "重审不得把整批重新推进"
        session.expire_all()
        item = session.scalar(
            select(ImportBatchItem).where(ImportBatchItem.job_id == job_id)
        )
        assert item.status is ImportBatchItemStatus.awaiting_review
        assert item.error_code is None
        other = session.get(ImportBatchItem, other_item_id, populate_existing=True)
        assert other.status is ImportBatchItemStatus.failed
        assert other.error_code == "OTHER_ITEM_FAILED"


def test_manifest_recovery_rejects_item_from_another_paper(sessions, tmp_path, monkeypatch):
    """批次项不属于当前任务/试卷时不是可恢复项，提交被拒且不写状态。"""

    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        _make_manifest_job(session, job_id, item_status=ImportBatchItemStatus.failed, wrong_paper=True)

        async def submit():
            try:
                await _submit(job_id, uuid.uuid4())
            except BusinessError as exc:
                return exc.code
            return None

        assert asyncio.run(submit()) == ErrorCode.TASK_NOT_RETRYABLE
        assert _marker(session, job_id) == {}


@pytest.mark.parametrize(
    "item_status",
    [ImportBatchItemStatus.running, ImportBatchItemStatus.queued, ImportBatchItemStatus.skipped],
)
def test_non_recoverable_item_states_are_rejected(
    sessions, tmp_path, monkeypatch, item_status
):
    """item 不在 failed/awaiting_review 时既不构成锚点，也不能被当成可重审任务。"""

    from app.utils.errors import BusinessError, ErrorCode

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        _make_manifest_job(session, job_id, item_status=item_status)

        async def submit():
            try:
                await _submit(job_id, uuid.uuid4())
            except BusinessError as exc:
                return exc.code
            return None

        assert asyncio.run(submit()) == ErrorCode.TASK_NOT_RETRYABLE
        assert _marker(session, job_id) == {}
        session.expire_all()
        assert session.get(ImportJob, job_id).status is ImportJobStatus.failed
        assert session.scalar(
            select(ImportBatchItem.status).where(ImportBatchItem.job_id == job_id)
        ) is item_status


def test_awaiting_review_item_is_a_valid_recovery_anchor(sessions, tmp_path, monkeypatch):
    """awaiting_review 的当前 item 同样构成可恢复锚点，且状态不被提交改写。"""

    with sessions() as session:
        job_id, _candidates, _snapshot = _build_recoverable(session, tmp_path, monkeypatch)
        _make_manifest_job(session, job_id, item_status=ImportBatchItemStatus.awaiting_review)
        _job, dispatch = _submit_recovery(job_id)
        assert dispatch is True
        marker = _marker(session, job_id)
        assert marker["status"] == "pending"
        assert marker["request_parameters"] == {"max_attempts": 5, "retry_delay_seconds": 10}

        session.expire_all()
        assert session.scalar(
            select(ImportBatchItem.status).where(ImportBatchItem.job_id == job_id)
        ) is ImportBatchItemStatus.awaiting_review
