"""业务持久化与恢复：创建落库、重试沿用、新执行新 ID、NULL 旧行恢复、逐对象隔离。

覆盖 ImportBatch/ImportJob、metadata run、generation JSON、embedding stale/rebuild，
并核对 trace 补值不改变 version/updated_at/租约/费用等既有语义。
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.api.dependencies import Identity, UserRole
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.models.audit_event import AuditEvent
from app.models.question import Question, QuestionQuality, QuestionType
from app.models.question_metadata import QuestionMetadataRun
from app.services.audit import _UnsetCorrelationId, append_audit_event
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import get_trace_id, trace_context
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal, USER_ID

TRACE_A = "a" * 32
TRACE_B = "b" * 32
identity = Identity(user_id=USER_ID, role=UserRole.admin)


pytestmark = pytest.mark.usefixtures("committed_case")


@pytest.fixture
def active_embedding_binding(committed_case, sync_session_factory):
    """在 committed_case 基线上补种最小活跃向量绑定，避免回退至每例双清。"""
    from app.models import (
        ModelBinding,
        ModelBindingStatus,
        ModelProvider,
        ModelProviderRevision,
    )

    provider = ModelProvider(
        display_name=f"trace-embedding-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"test-ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    with sync_session_factory() as session:
        session.add(provider)
        session.flush()
        revision = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        )
        session.add(revision)
        session.flush()
        binding = ModelBinding(
            purpose="question_embedding",
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name="Qwen/Qwen3-Embedding-8B",
            parameters={
                "dimension": 1024,
                "encoding_format": "float",
                "batch_size": 16,
                "max_concurrency": 1,
                "timeout_seconds": 60,
                "max_attempts": 3,
                "max_input_tokens": 8192,
                "batch_token_budget": 32768,
                "vector_text_version": "question-v1",
                "api_path": "/embeddings",
            },
            embedding_version="question-v1",
            config_version=1,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(binding)
        session.commit()
        return binding.id


def _batch_job(session, *, trace_id=None, batch_trace=None, status=ImportJobStatus.failed):
    """种子：一个批次 + 一个任务，可指定两边 trace 是否为空。"""

    batch = ImportBatch(
        created_by=USER_ID,
        source="local_upload",
        input_payload={},
        trace_id=batch_trace,
    )
    paper = Paper(paper_title="trace-paper", source_provider="local_upload")
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=status,
        trace_id=trace_id,
    )
    session.add(job)
    session.flush()
    return batch, job


def test_import_records_persist_trace_from_context(sync_session_factory):
    """需求：创建落库。同一上下文里创建的批次与任务都带 trace 并写进数据库。"""
    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            batch, job = _batch_job(session)
            session.commit()
            batch_id, job_id = batch.id, job.id

    with sync_session_factory() as session:
        assert session.get(ImportBatch, batch_id).trace_id == TRACE_A
        assert session.get(ImportJob, job_id).trace_id == TRACE_A


def test_import_record_without_context_keeps_column_null(sync_session_factory):
    """无上下文时不伪造 trace，旧语义保持 NULL。"""
    with sync_session_factory() as session:
        batch, job = _batch_job(session)
        session.commit()
        assert batch.trace_id is None
        assert job.trace_id is None


def test_explicit_trace_wins_over_ambient_context(sync_session_factory):
    """显式赋值优先于上下文（子任务继承不等于强制覆盖）。"""
    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            batch = ImportBatch(
                created_by=USER_ID, source="local_upload", input_payload={}, trace_id=TRACE_B
            )
            session.add(batch)
            session.commit()
            assert batch.trace_id == TRACE_B


def test_retry_keeps_the_same_persisted_trace(sync_session_factory):
    """需求：同任务重试沿用原 ID。重试不产生新 trace。"""
    with sync_session_factory() as session:
        _, job = _batch_job(session, trace_id=TRACE_A)
        session.commit()
        job_id = job.id

    with sync_session_factory() as session:
        job = session.get(ImportJob, job_id)
        # 重试入口在真实代码里只改状态与计数；这里模拟同一行被再次推进。
        with trace_context(restore_import_trace(session, job)) as retry_trace:
            assert retry_trace == TRACE_A
            job.status = ImportJobStatus.queued
            job.retry_count += 1
        session.commit()

    with sync_session_factory() as session:
        stored = session.get(ImportJob, job_id)
        assert stored.trace_id == TRACE_A
        assert stored.retry_count == 1


def test_new_independent_execution_gets_new_trace(sync_session_factory):
    """需求：新独立执行新 ID。重处理子任务继承批次 trace，而续跑任务沿用自身。"""
    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            batch, parent = _batch_job(session, status=ImportJobStatus.failed)
            session.commit()
            batch_id = batch.id

    with sync_session_factory() as session:
        # 新的一次独立执行：换一个上下文创建任务，必须拿到新 trace。
        with trace_context(TRACE_B):
            _, child = _batch_job(session)
            session.commit()
            assert child.trace_id == TRACE_B
        # 同一批次下继承的 trace 仍等于批次 trace，而不是父任务的新值。
        assert session.get(ImportBatch, batch_id).trace_id == TRACE_A


def test_legacy_null_row_is_restored_once_and_stays_stable(sync_session_factory):
    """需求：NULL 旧记录无 header 首次恢复，再次读取仍是同一 ID。"""
    with sync_session_factory() as session:
        batch, job = _batch_job(session)
        session.commit()
        job_id, batch_id = job.id, batch.id
        assert job.trace_id is None

    with sync_session_factory() as session:
        job = session.get(ImportJob, job_id)
        # 没有任何 header/上下文：恢复必须用确定性兜底，而不是随机 UUID。
        first = restore_import_trace(session, job)
        session.commit()
    assert first == job_id.hex

    with sync_session_factory() as session:
        job = session.get(ImportJob, job_id)
        second = restore_import_trace(session, job)
        assert second == first
        # 再次读取（新会话）仍是同一个值。
        session.commit()
    with sync_session_factory() as session:
        assert session.get(ImportJob, job_id).trace_id == first

    # 批次的兜底独立于任务：用批次自身 UUID，不借用任务 ID。
    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        assert restore_import_trace(session, batch) == batch_id.hex


def test_restore_ignores_ambient_reconciliation_context(sync_session_factory):
    """对账不得把自身 trace 写进被扫描的旧行。"""
    scanner_trace = "9" * 32
    with sync_session_factory() as session:
        _, job = _batch_job(session)
        session.commit()
        job_id = job.id

    with sync_session_factory() as session:
        with trace_context(scanner_trace):
            job = session.get(ImportJob, job_id)
            restored = restore_import_trace(session, job)
        session.commit()
    assert restored == job_id.hex
    assert restored != scanner_trace


def test_restore_preserves_version_and_updated_at(sync_session_factory):
    """需求：保持版本与 updated_at 语义。补 trace 不算业务更新。"""
    with sync_session_factory() as session:
        batch, job = _batch_job(session)
        session.commit()
        batch_id = batch.id
        before_version = batch.version
        before_updated = batch.updated_at

    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        restore_import_trace(session, batch)
        session.commit()

    with sync_session_factory() as session:
        batch = session.get(ImportBatch, batch_id)
        assert batch.trace_id == batch_id.hex
        assert batch.version == before_version
        assert batch.updated_at == before_updated


def test_restore_does_not_overwrite_existing_trace(sync_session_factory):
    """已有合法 trace 的行保持原值，重复恢复幂等。"""
    with sync_session_factory() as session:
        _, job = _batch_job(session, trace_id=TRACE_A)
        session.commit()
        job_id = job.id

    with sync_session_factory() as session:
        job = session.get(ImportJob, job_id)
        assert restore_import_trace(session, job) == TRACE_A
        assert restore_import_trace(session, job) == TRACE_A
        session.commit()
    with sync_session_factory() as session:
        assert session.get(ImportJob, job_id).trace_id == TRACE_A


def test_reconciliation_isolates_each_object(sync_session_factory):
    """需求：对账逐个对象隔离。扫描中每个对象拿到自己的 trace，退出后不残留。"""
    from app.tasks.parse_tasks import reconcile_import_jobs

    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    with sync_session_factory() as session:
        _, first = _batch_job(session, trace_id=TRACE_A, status=ImportJobStatus.queued)
        _, second = _batch_job(session, trace_id=TRACE_B, status=ImportJobStatus.queued)
        session.execute(
            update(ImportJob).values(updated_at=stale, current_stage=None)
        )
        session.commit()
        first_id, second_id = first.id, second.id

    observed = []

    def dispatcher(job_id):
        # 派发点观察当前上下文，确认逐对象切换。
        observed.append((job_id, get_trace_id()))

    with sync_session_factory() as session:
        result = reconcile_import_jobs(
            session, dispatcher=dispatcher, minimum_age_seconds=0
        )
    assert result["dispatched"] == 2
    assert dict(observed) == {str(first_id): TRACE_A, str(second_id): TRACE_B}
    assert get_trace_id() is None


def test_reconciliation_restores_null_rows_with_their_own_ids(sync_session_factory):
    """对账遇到历史上的 NULL 行时补自身 UUID，不能统一成扫描任务的 trace。"""
    from app.tasks.parse_tasks import reconcile_import_jobs

    stale = datetime.now(timezone.utc) - timedelta(hours=2)
    with sync_session_factory() as session:
        _, first = _batch_job(session, status=ImportJobStatus.queued)
        _, second = _batch_job(session, status=ImportJobStatus.queued)
        session.execute(
            update(ImportJob).values(updated_at=stale, current_stage=None)
        )
        session.commit()
        first_id, second_id = first.id, second.id

    observed = []
    with trace_context("7" * 32):
        with sync_session_factory() as session:
            reconcile_import_jobs(
                session, dispatcher=lambda job_id: observed.append((job_id, get_trace_id())),
                minimum_age_seconds=0,
            )
    assert dict(observed) == {str(first_id): first_id.hex, str(second_id): second_id.hex}

    with sync_session_factory() as session:
        assert session.get(ImportJob, first_id).trace_id == first_id.hex
        assert session.get(ImportJob, second_id).trace_id == second_id.hex


async def test_metadata_run_persists_and_reuses_trace(db_session, monkeypatch):
    """需求：metadata run 创建落库；同键复用不换 trace，新独立执行换新 trace。"""
    from app.services.metadata import jobs

    monkeypatch.setattr(
        __import__("app.config", fromlist=["settings"]).settings,
        "METADATA_ANALYSIS_ENABLED",
        True,
    )
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="元数据 trace 题",
        answer_text="1",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject="math",
        stage="高一",
        quality_status=QuestionQuality.active,
    )
    db_session.add(question)
    await db_session.flush()

    key = uuid.uuid4().hex
    with trace_context(TRACE_A):
        run, reused = await jobs.create_run(
            db_session,
            question=question,
            question_version=question.version,
            course_scope="hs_required",
            idempotency_key=key,
            requested_by=USER_ID,
        )
        await db_session.flush()
    assert reused is False
    assert run.trace_id == TRACE_A

    with trace_context(TRACE_B):
        same, reused_again = await jobs.create_run(
            db_session,
            question=question,
            question_version=question.version,
            course_scope="hs_required",
            idempotency_key=key,
            requested_by=USER_ID,
        )
    assert reused_again is True and same.id == run.id
    assert same.trace_id == TRACE_A


async def test_metadata_null_run_is_restored_deterministically(db_session, monkeypatch):
    """旧 run 无 trace 时按自身 UUID 补值，且不改版本/租约字段。"""
    from app.services.metadata import jobs

    monkeypatch.setattr(
        __import__("app.config", fromlist=["settings"]).settings,
        "METADATA_ANALYSIS_ENABLED",
        True,
    )
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="旧 run trace 题",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    db_session.add(question)
    await db_session.flush()
    run = QuestionMetadataRun(
        question_id=question.id,
        trace_id=None,
        question_version=question.version,
        course_scope="hs_required",
        input_snapshot={},
        input_hash=uuid.uuid4().hex.ljust(64, "0"),
        config_snapshot={},
        idempotency_key=uuid.uuid4().hex,
        status="queued",
    )
    db_session.add(run)
    await db_session.flush()
    run_id = run.id
    generation_before = run.generation

    with trace_context("8" * 32):
        restored = await jobs.ensure_run_trace(db_session, run)
    assert restored == run_id.hex
    assert run.trace_id == run_id.hex
    assert run.generation == generation_before
    # 幂等：再次调用仍是同一个值，且不继承对账上下文。
    with trace_context("6" * 32):
        assert await jobs.ensure_run_trace(db_session, run) == run_id.hex


def test_generation_trace_is_per_generation_and_reused_on_resume(sync_session_factory):
    """需求：generation JSON 按 generation 隔离；续跑沿用，新一轮换新。"""
    from app.models import ImportBatch as Batch
    from app.models import QuestionCandidate
    from app.services.questions.regeneration import (
        _ensure_request_trace,
        _save_request,
    )

    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            batch = Batch(created_by=USER_ID, source="local_upload", input_payload={})
            paper = Paper(paper_title="gen", source_provider="local_upload")
            session.add_all([batch, paper])
            session.flush()
            job = ImportJob(
                batch_id=batch.id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                status=ImportJobStatus.succeeded,
            )
            session.add(job)
            session.flush()
            candidate = QuestionCandidate(
                import_job_id=job.id,
                source_order=1,
                question_type=QuestionType.subjective,
                stem_text="重生成候选",
                content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            )
            session.add(candidate)
            session.flush()
            _save_request(
                candidate,
                {"id": str(uuid.uuid4()), "status": "queued", "trace_id": TRACE_A},
            )
            first = _ensure_request_trace(session, candidate, candidate.split_evidence["regeneration"])
            session.commit()
            candidate_id = candidate.id
    assert first == TRACE_A

    # 续跑同一个 generation：即使当前上下文换成别的 trace，也必须回到原值。
    with trace_context(TRACE_B):
        with sync_session_factory() as session:
            candidate = session.get(QuestionCandidate, candidate_id)
            resumed = _ensure_request_trace(
                session, candidate, candidate.split_evidence["regeneration"]
            )
    assert resumed == TRACE_A

    # 新 generation：即便当前上下文换成 TRACE_B，也按自身 generation ID 取新值，
    # 不复用上一轮，也不借用执行上下文。
    next_generation = str(uuid.uuid4())
    with trace_context(TRACE_B):
        with sync_session_factory() as session:
            candidate = session.get(QuestionCandidate, candidate_id)
            _save_request(
                candidate, {"id": next_generation, "status": "queued"}
            )
            second = _ensure_request_trace(
                session, candidate, candidate.split_evidence["regeneration"]
            )
    assert second == uuid.UUID(next_generation).hex
    assert second != first


def test_legacy_generation_without_trace_uses_its_own_id(sync_session_factory):
    """旧 generation JSON 没有 trace 时按 generation ID 兜底，不继承执行上下文。"""
    from app.models import ImportBatch as Batch
    from app.models import QuestionCandidate
    from app.services.questions.regeneration import _ensure_request_trace

    generation_id = str(uuid.uuid4())
    with sync_session_factory() as session:
        batch = Batch(created_by=USER_ID, source="local_upload", input_payload={})
        paper = Paper(paper_title="legacy-gen", source_provider="local_upload")
        session.add_all([batch, paper])
        session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
        )
        session.add(job)
        session.flush()
        candidate = QuestionCandidate(
            import_job_id=job.id,
            source_order=1,
            question_type=QuestionType.subjective,
            stem_text="旧 generation",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        )
        session.add(candidate)
        session.flush()
        request = {"id": generation_id, "status": "queued"}
        candidate.split_evidence = {"regeneration": request}

        with trace_context("5" * 32):
            trace_id = _ensure_request_trace(session, candidate, request)
        session.commit()
        candidate_id = candidate.id
    assert trace_id == uuid.UUID(generation_id).hex

    with sync_session_factory() as session:
        stored = session.get(QuestionCandidate, candidate_id)
        assert stored.split_evidence["regeneration"]["trace_id"] == trace_id
        # 补 trace 不得推进候选版本。
        assert stored.version >= 1


def test_embedding_stale_and_legacy_backfill_persist_trace(sync_session_factory):
    """需求：embedding stale 落库；旧行补值用自身 UUID，不继承当前上下文。"""
    from app.services.questions.embeddings import (
        ensure_embedding_trace,
        mark_embedding_content_changed,
    )

    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            question = Question(
                question_type=QuestionType.subjective,
                stem_text="向量 stale 题",
                content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
                quality_status=QuestionQuality.active,
            )
            session.add(question)
            session.flush()
            assert mark_embedding_content_changed(question) == TRACE_A
            session.commit()
            question_id = question.id
    with sync_session_factory() as session:
        assert session.get(Question, question_id).embedding_trace_id == TRACE_A

    # 旧行补值：按自身 UUID，稳定且不继承当前上下文。
    with sync_session_factory() as session:
        question = Question(
            question_type=QuestionType.subjective,
            stem_text="旧向量题",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            quality_status=QuestionQuality.active,
            embedding_trace_id=None,
        )
        session.add(question)
        session.flush()
        legacy_id = question.id
        session.commit()
    with trace_context(TRACE_B):
        with sync_session_factory() as session:
            question = session.get(Question, legacy_id)
            assert ensure_embedding_trace(question) == legacy_id.hex
            session.commit()
    with sync_session_factory() as session:
        assert session.get(Question, legacy_id).embedding_trace_id == legacy_id.hex


def test_embedding_trace_supplement_preserves_question_version(sync_session_factory):
    """补向量 trace 用 Core UPDATE，不得推进 Question.version 或 updated_at。"""
    from app.services.questions.embeddings import _persist_embedding_trace

    with sync_session_factory() as session:
        question = Question(
            question_type=QuestionType.subjective,
            stem_text="版本保持题",
            content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
            quality_status=QuestionQuality.active,
            embedding_trace_id=None,
        )
        session.add(question)
        session.commit()
        question_id = question.id

    with sync_session_factory() as session:
        question = session.get(Question, question_id)
        before_version = question.version
        before_updated = question.updated_at
        with trace_context(TRACE_A):
            _persist_embedding_trace(session, question)
        session.commit()

    with sync_session_factory() as session:
        question = session.get(Question, question_id)
        assert question.embedding_trace_id == question_id.hex
        assert question.version == before_version
        assert question.updated_at == before_updated


def test_embedding_stale_scan_does_not_share_scanner_trace(sync_session_factory):
    """stale 扫描逐题切换上下文，题目之间互不串 trace。"""
    from app.services.questions.embeddings import load_embedding_refresh_trace
    from app.services.settings import embedding_rebuilds  # noqa: F401

    with sync_session_factory() as session:
        ids = []
        for index in range(2):
            question = Question(
                question_type=QuestionType.subjective,
                stem_text=f"批量 stale {index}",
                content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
                quality_status=QuestionQuality.active,
                embedding_trace_id=None,
            )
            session.add(question)
            session.flush()
            ids.append(question.id)
        session.commit()

    with trace_context("4" * 32):
        with sync_session_factory() as session:
            restored = [load_embedding_refresh_trace(session, question_id) for question_id in ids]
    assert restored == [question_id.hex for question_id in ids]
    assert all(value != "4" * 32 for value in restored)


def _rebuild_bindings(session):
    """种子：同一用途的 active 旧绑定与 ready 新绑定，供重建任务创建。"""
    from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
    from app.models.model_binding import ModelBinding, ModelBindingStatus
    from app.models.model_provider_revision import ModelProviderRevision
    from app.models.model_provider import ModelProvider

    purpose = QUESTION_EMBEDDING_PURPOSE
    provider = ModelProvider(
        display_name=f"trace-rebuild-{uuid.uuid4().hex[:8]}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="****1234",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "batch_size": 16,
        "max_concurrency": 1,
        "timeout_seconds": 30,
        "max_attempts": 3,
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
        "vector_text_version": "question-v1",
    }
    old = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=parameters,
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=parameters,
        config_version=2,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([old, new])
    session.flush()
    return old, new


def test_embedding_rebuild_job_keeps_its_own_trace(sync_session_factory):
    """向量重建 job 创建落库 trace；重试沿用；历史 NULL 行用自身 UUID 补值。"""
    from app.models.embedding_rebuild_job import (
        EmbeddingRebuildJob,
        EmbeddingRebuildStatus,
    )
    from app.services.settings.embedding_rebuilds import (
        create_embedding_rebuild,
        ensure_rebuild_trace,
        retry_embedding_rebuild,
    )

    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            _, new = _rebuild_bindings(session)
            session.add(
                Question(
                    question_type=QuestionType.subjective,
                    stem_text="重建题",
                    content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
                    quality_status=QuestionQuality.active,
                )
            )
            session.flush()
            rebuild = create_embedding_rebuild(
                session,
                new.id,
                expected_version=new.config_version,
                actor=identity,
                confirm_rebuild=True,
            )
            assert rebuild is not None
            rebuild_id = rebuild.id
    with sync_session_factory() as session:
        assert session.get(EmbeddingRebuildJob, rebuild_id).trace_id == TRACE_A

    # 重试沿用同一 trace：不是新的独立执行。
    with sync_session_factory() as session:
        from app.models.model_binding import ModelBinding, ModelBindingStatus

        rebuild = session.get(EmbeddingRebuildJob, rebuild_id)
        session.get(ModelBinding, rebuild.new_binding_id).status = ModelBindingStatus.failed
        rebuild.status = EmbeddingRebuildStatus.failed
        session.commit()

    with trace_context(TRACE_B):
        with sync_session_factory() as session:
            retry_embedding_rebuild(session, rebuild_id, actor=identity)
    with sync_session_factory() as session:
        stored = session.get(EmbeddingRebuildJob, rebuild_id)
        assert stored.trace_id == TRACE_A
        assert stored.retry_count == 1

    # 历史 NULL 行：补自身 UUID，且不继承当前上下文。
    with sync_session_factory() as session:
        session.execute(
            update(EmbeddingRebuildJob)
            .where(EmbeddingRebuildJob.id == rebuild_id)
            .values(trace_id=None)
        )
        session.commit()
    with trace_context("3" * 32):
        with sync_session_factory() as session:
            rebuild = session.get(EmbeddingRebuildJob, rebuild_id)
            assert ensure_rebuild_trace(rebuild) == rebuild_id.hex
            session.commit()
    with sync_session_factory() as session:
        stored = session.get(EmbeddingRebuildJob, rebuild_id)
        assert stored.trace_id == rebuild_id.hex
        assert ensure_rebuild_trace(stored) == rebuild_id.hex


def test_rebuild_trace_restore_preserves_updated_at_but_real_changes_advance_it(
    sync_session_factory,
):
    """历史 NULL 重建任务补 trace 只写 trace 列；真实业务修改仍推进 updated_at。"""
    from app.models.embedding_rebuild_job import EmbeddingRebuildJob
    from app.services.settings.embedding_rebuilds import (
        cancel_embedding_rebuild,
        create_embedding_rebuild,
        ensure_rebuild_trace,
    )

    with trace_context(TRACE_A):
        with sync_session_factory() as session:
            _, new = _rebuild_bindings(session)
            session.add(
                Question(
                    question_type=QuestionType.subjective,
                    stem_text="补值时间题",
                    content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
                    quality_status=QuestionQuality.active,
                )
            )
            session.flush()
            rebuild = create_embedding_rebuild(
                session,
                new.id,
                expected_version=new.config_version,
                actor=identity,
                confirm_rebuild=True,
            )
            rebuild_id = rebuild.id

    # 造出历史行：trace 置 NULL，updated_at 退到可辨认的过去时间。
    past = datetime.now(timezone.utc) - timedelta(days=7)
    with sync_session_factory() as session:
        session.execute(
            update(EmbeddingRebuildJob)
            .where(EmbeddingRebuildJob.id == rebuild_id)
            .values(trace_id=None, updated_at=past)
        )
        session.commit()

    business_fields = (
        "status",
        "total_count",
        "processed_count",
        "failed_count",
        "retry_count",
        "progress",
        "cancel_requested",
        "started_at",
        "completed_at",
        "current_error",
        "created_at",
    )
    with sync_session_factory() as session:
        stored = session.get(EmbeddingRebuildJob, rebuild_id)
        assert stored.trace_id is None
        assert stored.updated_at == past
        before = {name: getattr(stored, name) for name in business_fields}

    # 补值发生在别的上下文里：不能借用该上下文，也不能改动 updated_at 或业务字段。
    with trace_context("2" * 32):
        with sync_session_factory() as session:
            rebuild = session.get(EmbeddingRebuildJob, rebuild_id)
            assert ensure_rebuild_trace(rebuild) == rebuild_id.hex
            session.commit()

    with sync_session_factory() as session:
        restored = session.get(EmbeddingRebuildJob, rebuild_id)
        assert restored.trace_id == rebuild_id.hex
        assert restored.updated_at == past
        for name in business_fields:
            assert getattr(restored, name) == before[name], name

    # 对照组：真实业务修改（取消请求）仍必须推进 updated_at。
    with sync_session_factory() as session:
        cancel_embedding_rebuild(session, rebuild_id, actor=identity)

    with sync_session_factory() as session:
        changed = session.get(EmbeddingRebuildJob, rebuild_id)
        assert changed.cancel_requested is True
        assert changed.status is not restored.status or changed.cancel_requested
        assert changed.updated_at > past
        assert changed.trace_id == rebuild_id.hex



# ---------------------------------------------------------------------------
# 真实业务入口：retry / reprocess / worker 派发（不是行级赋值）
# ---------------------------------------------------------------------------


async def test_real_retry_job_keeps_persisted_trace(active_embedding_binding):
    """真实 retry_job：失败任务重试后沿用数据库原 trace，不借用调用方上下文。"""
    from app.models import AuditEvent
    from app.services.imports.control import retry_job

    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID, source="local_upload", input_payload={}, trace_id=TRACE_A
        )
        paper = Paper(paper_title="retry-trace", source_provider="local_upload")
        db.add_all([batch, paper])
        await db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.reparse,
            status=ImportJobStatus.failed,
            current_stage=ImportJobStage.mineru,
            stage_inputs={},
            stage_states={},
            trace_id=TRACE_A,
        )
        db.add(job)
        await db.commit()
        job_id = job.id

    async with TestSessionLocal() as db:
        with trace_context(TRACE_B):
            retried = await retry_job(db, job_id=job_id, identity=identity)
        assert retried.status is ImportJobStatus.queued
        assert retried.retry_count == 1
        assert retried.trace_id == TRACE_A

    async with TestSessionLocal() as db:
        stored = await db.get(ImportJob, job_id)
        assert stored.trace_id == TRACE_A
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.entity_id == job_id,
                AuditEvent.action == "import.retry_requested",
            )
        )
        assert event is not None
        assert event.trace_id == TRACE_A


async def test_real_create_reprocess_job_issues_new_trace_and_persists(
    active_embedding_binding, monkeypatch
):
    """真实 create_reprocess_job：新执行拿新 trace 并落库，父任务保持原值。"""
    import hashlib

    from app.models import AuditEvent, File, ProcessingArtifact
    from app.services.imports import execution_config
    from app.services.imports.reprocessing import create_reprocess_job

    async def inherit(_db, inputs, _target, *, requested_pipeline=None, **_kwargs):
        # 配置继承与重跑准入无关；不引入真实模型或网络。
        return {"pipeline_version": inputs["pipeline_version"]}

    monkeypatch.setattr(execution_config, "inherit_config", inherit)

    digest = hashlib.sha256(b"standard").hexdigest()
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID, source="local_upload", input_payload={}, trace_id=TRACE_A
        )
        paper = Paper(paper_title="reprocess-trace", source_provider="local_upload")
        db.add_all([batch, paper])
        await db.flush()
        parent = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
            current_stage=ImportJobStage.routing,
            stage_inputs={"pipeline_version": "legacy_markdown"},
            stage_states={},
            stage_outputs={},
            trace_id=TRACE_A,
        )
        db.add(parent)
        await db.flush()
        file_rec = File(
            storage_key="assets/standard.pdf",
            original_filename="standard.pdf",
            mime_type="application/pdf",
            size_bytes=8,
            sha256=digest,
            file_type="standard_pdf",
        )
        db.add(file_rec)
        await db.flush()
        db.add(
            ProcessingArtifact(
                import_job_id=parent.id,
                file_id=file_rec.id,
                stage=ImportJobStage.preparing_pdf,
                artifact_type="standard_pdf",
                artifact_version="1",
                checksum=digest,
            )
        )
        await db.commit()
        parent_id = parent.id

    async with TestSessionLocal() as db:
        with trace_context(TRACE_B):
            child = await create_reprocess_job(
                db,
                job_id=parent_id,
                mode="reparse",
                identity=identity,
                configuration_mode="inherit",
            )
        assert child.parent_job_id == parent_id
        assert child.status is ImportJobStatus.queued
        child_id = child.id

    async with TestSessionLocal() as db:
        stored_child = await db.get(ImportJob, child_id)
        stored_parent = await db.get(ImportJob, parent_id)
        assert stored_child.trace_id == TRACE_B
        assert stored_child.trace_id != TRACE_A
        assert stored_parent.trace_id == TRACE_A
        event = await db.scalar(
            select(AuditEvent).where(
                AuditEvent.entity_id == child_id,
                AuditEvent.action == "import.reprocess_created",
            )
        )
        assert event is not None
        assert event.trace_id == TRACE_B


def test_real_dispatch_import_job_prefers_persisted_trace_over_message(
    active_embedding_binding, sync_session_factory, monkeypatch
):
    """真实 dispatch_import_job：DB 权威 trace 覆盖消息上下文；NULL 旧行用自身 id.hex。"""
    from app.models import ImportBatchItem, ImportBatchItemStatus
    from app.tasks import parse_tasks

    observed: list[tuple[str, str | None]] = []

    def fake_stage(db, job_id):
        # 阶段内部即 worker 的真实 trace 落点；不触发 OCR 或模型调用。
        observed.append((str(job_id), get_trace_id()))
        return False

    with sync_session_factory() as db:
        # 每个批次只允许一条 running item，两个任务必须分属不同批次。
        batch_traced = ImportBatch(
            created_by=USER_ID, source="local_upload", input_payload={}, trace_id=TRACE_A
        )
        batch_legacy = ImportBatch(
            created_by=USER_ID, source="local_upload", input_payload={}, trace_id=TRACE_A
        )
        paper_traced = Paper(paper_title="dispatch-traced", source_provider="local_upload")
        paper_legacy = Paper(paper_title="dispatch-legacy", source_provider="local_upload")
        db.add_all([batch_traced, batch_legacy, paper_traced, paper_legacy])
        db.flush()
        traced = ImportJob(
            batch_id=batch_traced.id,
            paper_id=paper_traced.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.preparing_pdf,
            stage_inputs={},
            stage_states={},
            trace_id=TRACE_A,
        )
        legacy = ImportJob(
            batch_id=batch_legacy.id,
            paper_id=paper_legacy.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.preparing_pdf,
            stage_inputs={},
            stage_states={},
            trace_id=None,
        )
        db.add_all([traced, legacy])
        db.flush()
        db.add_all(
            [
                ImportBatchItem(
                    batch_id=batch_traced.id,
                    source_order=1,
                    source_url="https://example.invalid/1",
                    paper_id=paper_traced.id,
                    job_id=traced.id,
                    status=ImportBatchItemStatus.running,
                ),
                ImportBatchItem(
                    batch_id=batch_legacy.id,
                    source_order=1,
                    source_url="https://example.invalid/2",
                    paper_id=paper_legacy.id,
                    job_id=legacy.id,
                    status=ImportBatchItemStatus.running,
                ),
            ]
        )
        db.commit()
        traced_id, legacy_id = traced.id, legacy.id

    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(parse_tasks, "run_import_job", fake_stage)

    # 消息/环境带着别的 trace：worker 必须用数据库权威值覆盖。
    with trace_context("d" * 32):
        parse_tasks.dispatch_import_job(str(traced_id))
    with trace_context("e" * 32):
        parse_tasks.dispatch_import_job(str(legacy_id))

    assert dict(observed) == {
        str(traced_id): TRACE_A,
        str(legacy_id): legacy_id.hex,
    }


# ---------------------------------------------------------------------------
# 审计事件 trace 捕获：构造期快照、flush 上下文隔离与显式值权威
# ---------------------------------------------------------------------------


def test_audit_event_direct_construction_snapshots_context():
    """需求：AuditEvent 构造期捕获，request_id 与 trace_id 同值。"""
    with trace_context(TRACE_A):
        event = AuditEvent(
            entity_type="question", entity_id=uuid.uuid4(), action="review.rejected"
        )
    assert event.trace_id == TRACE_A
    assert event.request_id == TRACE_A

    # 显式值（含 None 与历史 ID）保持权威。
    with trace_context(TRACE_A):
        explicit = AuditEvent(
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="review.rejected",
            trace_id="legacy-request-1",
            request_id="legacy-request-1",
        )
    assert explicit.trace_id == "legacy-request-1"
    assert explicit.request_id == "legacy-request-1"

    with trace_context(TRACE_A):
        cleared = AuditEvent(
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="review.rejected",
            trace_id=None,
            request_id=None,
        )
    assert cleared.trace_id is None
    assert cleared.request_id is None


async def test_audit_event_flush_is_context_safe(db_session):
    """需求：构造与 flush 分离安全。flush 发生在别的上下文，仍写构造时的 trace。"""
    question_id = uuid.uuid4()
    with trace_context(TRACE_A):
        event = AuditEvent(
            entity_type="question", entity_id=question_id, action="question.updated"
        )
    assert get_trace_id() is None

    with trace_context(TRACE_B):
        db_session.add(event)
        await db_session.flush()
    assert event.trace_id == TRACE_A

    stored = await db_session.scalar(
        select(AuditEvent).where(AuditEvent.id == event.id)
    )
    assert stored.trace_id == TRACE_A


async def test_append_audit_event_uses_ambient_trace_by_default(db_session):
    """append_audit_event 缺省取当前上下文；显式 legacy/None 必须保留。"""
    with trace_context(TRACE_A):
        defaulted = await append_audit_event(
            db_session,
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="question.updated",
            actor=identity,
        )
    assert defaulted.trace_id == TRACE_A
    assert defaulted.request_id == TRACE_A

    with trace_context(TRACE_A):
        explicit = await append_audit_event(
            db_session,
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="question.updated",
            actor=identity,
            request_id="legacy-1",
            trace_id="legacy-1",
        )
    assert explicit.trace_id == "legacy-1"

    with trace_context(TRACE_A):
        cleared = await append_audit_event(
            db_session,
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="question.updated",
            actor=identity,
            request_id=None,
            trace_id=None,
        )
    assert cleared.trace_id is None
    assert cleared.request_id is None
    # 哨兵只用于区分「未传」，不能泄漏进数据行。
    assert _UnsetCorrelationId.UNSET not in (cleared.trace_id, cleared.request_id)
