"""初加工持久待办：发布留待办、幂等复用、输入失效与状态读取。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md` 验收条件
1、4，以及「数据与加工合同」中「任务应在正式入库事务内留下持久待办」「重复发布/
任务重复投递不得重复建活跃任务」「内容编辑后旧结果明确过期」。

全部使用 conftest 的 questionbank_test 专用库；不连接 broker，不调用模型。
"""

import uuid

import pytest
from sqlalchemy import select

from app.clients.split_constants import (
    QUESTION_ENRICHMENT_PURPOSE,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE,
    SOLUTION_GENERATION_PURPOSE,
)
from app.config import settings
from app.models import (
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.models.question_metadata import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.schemas.process_policy import parameter_defaults
from app.models.question_processing import (
    QuestionProcessingIdempotencyKey,
    QuestionProcessingResult,
    QuestionProcessingRun,
)
from app.services.question_processing import jobs
from app.services.secrets import encrypt_secret
from app.utils.errors import BusinessError, ErrorCode
from cryptography.fernet import Fernet

from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.test_question_processing_pipeline import seed_binding

pytestmark = pytest.mark.usefixtures("committed_case")

OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
SCOPE = "hs_required"
CATALOG_ENTRY = {
    "stable_id": "hs.set.membership",
    "name": "集合的运算",
    "category": "knowledge",
    "course_scope": SCOPE,
}


async def make_question(db, *, subject="math", **values):
    """构造一条正式题；默认字段满足初加工快照的全部读取需求。"""

    question = Question(
        question_type=QuestionType.subjective,
        stem_text="已知集合 A={1,2}，B={2,3}，求 A∩B。",
        options_json={"A": "{2}", "B": "{1,3}"},
        answer_text="A",
        solution_text="由交集定义直接列举公共元素。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject=subject,
        quality_status=QuestionQuality.active,
        **values,
    )
    db.add(question)
    await db.flush()
    return question


async def publish_catalog(db, *, status="published", entry=CATALOG_ENTRY):
    version = MetadataTaxonomyVersion(
        version_key=f"hs_math_{uuid.uuid4().hex[:8]}",
        subject="math",
        title="高中数学目录（测试）",
        status=status,
        course_scopes=[SCOPE],
        source_manifest={"title": "测试目录", "version": "v1", "fetched_at": "2026-10-05"},
        content_hash="a" * 64,
        published_at=jobs.now() if status == "published" else None,
    )
    db.add(version)
    await db.flush()
    db.add(
        MetadataTaxonomyEntry(
            taxonomy_version_id=version.id,
            stable_id=entry["stable_id"],
            name=entry["name"],
            category=entry["category"],
            course_scope=entry["course_scope"],
            aliases=[],
            source_refs=["test"],
            description=entry["name"],
            sort_order=0,
        )
    )
    await db.flush()
    return version


async def enqueue(
    db,
    question,
    *,
    key=None,
    requested_by=None,
    mode="full",
    solution_thinking_level=None,
):
    return await db.run_sync(
        lambda sync: jobs.enqueue_sync(
            sync,
            question,
            idempotency_key=key or uuid.uuid4().hex,
            requested_by=requested_by,
            mode=mode,
            solution_thinking_level=solution_thinking_level,
        )
    )


# --- 发布即留待办 -----------------------------------------------------------


async def test_enqueue_freezes_input_and_config_without_dispatching(db_session):
    """发布事务内只留持久待办：状态 queued、无租约、不接触 broker。"""

    await publish_catalog(db_session)
    question = await make_question(db_session)

    run = await enqueue(db_session, question)

    assert run.status == "queued"
    assert run.generation == 0 and run.attempts == 0
    assert run.lease_expires_at is None and run.started_at is None
    assert len(run.input_hash) == 64
    assert run.input_snapshot["schema_version"] == jobs.SCHEMA_VERSION
    assert run.input_snapshot["question_id"] == str(question.id)
    assert run.input_snapshot["stem_text"] == question.stem_text
    assert run.config_snapshot["protocol_version"] == jobs.SCHEMA_VERSION
    # 目录一次冻结：后续换目录不改这份快照。
    assert run.config_snapshot["catalog"][CATALOG_ENTRY["stable_id"]]["name"] == CATALOG_ENTRY["name"]
    assert run.config_snapshot["catalog_version"]
    assert run.trace_id


async def test_snapshot_marks_absent_catalog(db_session):
    """未配置模型/目录时仍要留下待办，把不可用留给执行与读取路径解释。"""

    question = await make_question(db_session)

    run = await enqueue(db_session, question)

    assert run.config_snapshot["catalog"] is None
    assert run.config_snapshot["model"] is None
    assert run.config_snapshot["embedding"] is None


async def test_publishing_enqueues_one_run_per_question(db_session):
    """重复发布同一题不得产生第二条活跃待办。"""

    await publish_catalog(db_session)
    question = await make_question(db_session)

    first = await enqueue(db_session, question, key=f"publish:{question.id}")
    second = await enqueue(db_session, question, key=f"publish:{question.id}")

    assert first.id == second.id
    total = await db_session.scalar(
        select(QuestionProcessingRun.id).where(QuestionProcessingRun.question_id == question.id)
    )
    assert total == first.id


def seed_review_binding_sync(session, *, purpose=SOLUTION_GENERATION_PURPOSE):
    """在同步会话中写入生效的二次复核角色绑定。"""

    if not settings.MODEL_SECRET_ENCRYPTION_KEY.strip():
        settings.MODEL_SECRET_ENCRYPTION_KEY = Fernet.generate_key().decode()
    provider = ModelProvider(
        display_name=f"publish-enrichment-{uuid.uuid4().hex[:8]}",
        provider_type="openai_compatible",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=encrypt_secret("sk-test-not-sent"),
        api_key_mask="sk-***test",
        is_enabled=True,
        version=1,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    session.add(provider)
    session.flush()
    model_name = f"enrichment-model-{uuid.uuid4().hex[:6]}"
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        api_style="chat_completions",
        model_configs=[
            {
                "id": model_name,
                "supports_images": True,
                "max_output_tokens": 2048,
                "context_window": 32768,
            }
        ],
        created_by=OPERATOR_ID,
    )
    session.add(revision)
    session.flush()
    binding = ModelBinding(
        purpose=purpose,
        status=ModelBindingStatus.active,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=model_name,
        parameters={},
        config_version=1,
        is_enabled=True,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    session.add(binding)
    session.add(
        ModelProviderModel(
            provider_id=provider.id,
            model_id=model_name,
            display_name=model_name,
            max_output_tokens=2048,
            context_window=32768,
            supports_images=True,
            is_configured=True,
        )
    )
    session.flush()
    return binding


@pytest.mark.parametrize("automatic", [False, True])
def test_publish_candidate_leaves_todo_only_when_enabled(
    sync_session_factory, monkeypatch, automatic,
):
    """同一审核角色配置下，自动开关决定发布事务是否留下待办。"""

    from app.models import ImportBatch, ImportJob, ImportJobStatus, ImportJobType, Paper
    from app.models.question_candidate import CandidateStatus
    from app.services.questions.publishing import publish_candidate

    monkeypatch.setattr(settings, "QUESTION_PROCESSING_AUTO_ON_PUBLISH", automatic)
    with sync_session_factory() as session:
        binding = seed_review_binding_sync(session)
        batch = ImportBatch(created_by=OPERATOR_ID, source="local_upload", input_payload={})
        paper = Paper(paper_title="发布留待办试卷", source_provider="local_upload")
        session.add_all([batch, paper])
        session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            stage_inputs={},
        )
        session.add(job)
        session.flush()
        candidate = QuestionCandidate(
            import_job_id=job.id,
            source_order=1,
            question_no="1",
            question_type=QuestionType.subjective,
            stem_text="已知集合 A={1,2}，B={2,3}，求 A∩B。",
            answer_text="A",
            solution_text="由交集定义直接列举公共元素。",
            content_fingerprint="3" * 64,
            status=CandidateStatus.processing,
        )
        session.add(candidate)
        session.flush()

        publication = publish_candidate(
            session,
            candidate=candidate,
            paper_id=paper.id,
            job_id=job.id,
            kind="active",
            embedding_version=None,
            link_relation=False,
            copy_embedding=False,
        )
        session.commit()

        run = session.scalar(
            select(QuestionProcessingRun).where(
                QuestionProcessingRun.question_id == publication.question_id
            )
        )
        assert session.get(Question, publication.question_id) is not None
        if not automatic:
            assert run is None
            return
        assert run is not None
        assert run.status == "queued"
        assert run.idempotency_key == f"publish:{publication.question_id}"
        assert run.lease_expires_at is None
        assert run.attempts == 0
        assert run.input_snapshot["stem_text"] == candidate.stem_text
        assert run.input_hash
        assert run.config_snapshot["model"]["purpose"] == QUESTION_ENRICHMENT_PURPOSE
        assert run.config_snapshot["model"]["role"] == SOLUTION_GENERATION_PURPOSE
        assert run.config_snapshot["model"]["binding_id"] == str(binding.id)


@pytest.mark.parametrize("purpose", [QUESTION_ENRICHMENT_PURPOSE, REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE])
def test_publish_candidate_skips_todo_when_only_legacy_binding_exists(
    sync_session_factory, monkeypatch, purpose,
):
    """旧初加工或初审模型均不能替代二次复核角色。"""

    from app.models import ImportBatch, ImportJob, ImportJobStatus, ImportJobType, Paper
    from app.models.question_candidate import CandidateStatus
    from app.services.questions.publishing import publish_candidate

    monkeypatch.setattr(settings, "QUESTION_PROCESSING_AUTO_ON_PUBLISH", True)
    with sync_session_factory() as session:
        seed_review_binding_sync(session, purpose=purpose)
        batch = ImportBatch(created_by=OPERATOR_ID, source="local_upload", input_payload={})
        paper = Paper(paper_title="未配置用途发布试卷", source_provider="local_upload")
        session.add_all([batch, paper])
        session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            stage_inputs={},
        )
        session.add(job)
        session.flush()
        candidate = QuestionCandidate(
            import_job_id=job.id,
            source_order=1,
            question_no="1",
            question_type=QuestionType.subjective,
            stem_text="已知集合 A={1,2}，B={2,3}，求 A∪B。",
            answer_text="A",
            solution_text="由并集定义直接合并元素。",
            content_fingerprint="5" * 64,
            status=CandidateStatus.processing,
        )
        session.add(candidate)
        session.flush()

        publication = publish_candidate(
            session,
            candidate=candidate,
            paper_id=paper.id,
            job_id=job.id,
            kind="active",
            embedding_version=None,
            link_relation=False,
            copy_embedding=False,
        )
        session.commit()

        assert session.get(Question, publication.question_id) is not None
        assert session.scalars(select(QuestionProcessingRun)).all() == []
        assert session.scalars(select(QuestionProcessingIdempotencyKey)).all() == []


def test_publish_rollback_leaves_no_todo(sync_session_factory, monkeypatch):
    """已配置初加工用途时，发布事务回滚后待办一并回滚，不遗留孤儿任务。"""

    from app.models import ImportBatch, ImportJob, ImportJobStatus, ImportJobType, Paper
    from app.models.question_candidate import CandidateStatus
    from app.services.questions.publishing import publish_candidate

    monkeypatch.setattr(settings, "QUESTION_PROCESSING_AUTO_ON_PUBLISH", True)
    with sync_session_factory() as session:
        seed_review_binding_sync(session)
        session.commit()

    with sync_session_factory() as session:
        batch = ImportBatch(created_by=OPERATOR_ID, source="local_upload", input_payload={})
        paper = Paper(paper_title="回滚试卷", source_provider="local_upload")
        session.add_all([batch, paper])
        session.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            stage_inputs={},
        )
        session.add(job)
        session.flush()
        candidate = QuestionCandidate(
            import_job_id=job.id,
            source_order=1,
            question_no="1",
            question_type=QuestionType.subjective,
            stem_text="回滚候选",
            answer_text="A",
            solution_text="解析",
            content_fingerprint="4" * 64,
            status=CandidateStatus.processing,
        )
        session.add(candidate)
        session.flush()

        publish_candidate(
            session,
            candidate=candidate,
            paper_id=paper.id,
            job_id=job.id,
            kind="active",
            embedding_version=None,
            link_relation=False,
            copy_embedding=False,
        )
        session.rollback()

    with sync_session_factory() as session:
        assert session.scalars(select(QuestionProcessingRun)).all() == []
        assert session.scalars(select(Question)).all() == []


# --- 幂等与并发 -------------------------------------------------------------


async def test_same_idempotency_key_for_other_question_is_rejected(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    other = await make_question(db_session)

    key = uuid.uuid4().hex
    await enqueue(db_session, question, key=key)

    with pytest.raises(BusinessError) as excinfo:
        await enqueue(db_session, other, key=key)

    assert excinfo.value.code == ErrorCode.VERSION_CONFLICT


async def test_active_run_is_reused_for_new_key(db_session):
    """同题已有活跃任务时复用，不重复建活跃任务。"""

    await publish_catalog(db_session)
    question = await make_question(db_session)

    first = await enqueue(db_session, question, key=uuid.uuid4().hex)
    second = await enqueue(db_session, question, key=uuid.uuid4().hex)

    assert second.id == first.id


async def test_active_metadata_run_blocks_new_question_processing_run(db_session):
    """知识点与难度分析仍在途时，不新建初加工任务。"""

    from app.models.question_metadata import QuestionMetadataRun
    from app.services.metadata.snapshot import canonical_hash

    await publish_catalog(db_session)
    question = await make_question(db_session)
    payload = await db_session.run_sync(lambda sync: jobs.snapshot_sync(sync, question))
    db_session.add(
        QuestionMetadataRun(
            question_id=question.id,
            question_version=question.version,
            course_scope=SCOPE,
            input_snapshot=payload,
            input_hash=canonical_hash(payload),
            config_snapshot={},
            status="running",
            idempotency_key=uuid.uuid4().hex,
        )
    )
    await db_session.flush()

    with pytest.raises(BusinessError) as excinfo:
        await enqueue(db_session, question, key=uuid.uuid4().hex)

    assert excinfo.value.code == ErrorCode.VERSION_CONFLICT
    assert await db_session.scalar(
        select(QuestionProcessingRun.id).where(QuestionProcessingRun.question_id == question.id)
    ) is None


async def test_failed_metadata_run_does_not_freeze_prior_course_scope(db_session):
    """失败元数据分析的范围不约束下一次生成，避免反复扣费后失败。"""

    from app.models.question_metadata import QuestionMetadataRun
    from app.services.metadata.snapshot import canonical_hash

    await publish_catalog(db_session)
    question = await make_question(db_session)
    payload = await db_session.run_sync(lambda sync: jobs.snapshot_sync(sync, question))
    failed = QuestionMetadataRun(
        question_id=question.id,
        question_version=question.version,
        course_scope="hs_required_plus_selective",
        input_snapshot=payload,
        input_hash=canonical_hash(payload),
        config_snapshot={},
        status="failed",
        idempotency_key=uuid.uuid4().hex,
    )
    db_session.add(failed)
    await db_session.flush()

    run = await enqueue(db_session, question, key=uuid.uuid4().hex)

    assert run.config_snapshot["prior_metadata_run_id"] == str(failed.id)
    assert run.config_snapshot["prior_course_scope"] is None


async def test_terminal_run_allows_a_new_run(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)

    first = await enqueue(db_session, question, key=uuid.uuid4().hex)
    first.status = "ready"
    await db_session.flush()

    second = await enqueue(db_session, question, key=uuid.uuid4().hex)

    assert second.id != first.id
    assert second.status == "queued"


async def test_enqueue_invalidates_existing_projection(db_session):
    """重新分析时旧投影立即失效，不能继续作为检索依据。"""

    await publish_catalog(db_session)
    question = await make_question(db_session)
    first = await enqueue(db_session, question, key=uuid.uuid4().hex)
    first.status = "ready"
    db_session.add(
        QuestionProcessingResult(
            question_id=question.id,
            run_id=first.id,
            input_hash=first.input_hash,
            valid=True,
            search_text="旧摘要",
            content_hash="b" * 64,
        )
    )
    await db_session.flush()

    second = await enqueue(db_session, question, key=uuid.uuid4().hex)

    assert second.id != first.id
    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.valid is False


# --- 输入变化后的失效 -------------------------------------------------------


async def test_invalidate_marks_projection_and_active_runs_stale(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    run = await enqueue(db_session, question, key=uuid.uuid4().hex)
    run.status = "running"
    run.generation = 1
    db_session.add(
        QuestionProcessingResult(
            question_id=question.id,
            run_id=run.id,
            input_hash=run.input_hash,
            valid=True,
            search_text="旧摘要",
            content_hash="b" * 64,
        )
    )
    await db_session.flush()
    before = run.generation

    await jobs.invalidate(db_session, question.id)

    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.valid is False
    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "stale"
    assert refreshed.generation == before + 1
    assert refreshed.error_code == "input_changed"
    assert refreshed.lease_expires_at is None
    assert refreshed.finished_at is not None


async def test_invalidate_is_noop_without_projection_or_run(db_session):
    question = await make_question(db_session)

    await jobs.invalidate(db_session, question.id)

    assert await db_session.get(QuestionProcessingResult, question.id) is None


async def test_invalidate_keeps_terminal_runs_untouched(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    run = await enqueue(db_session, question, key=uuid.uuid4().hex)
    run.status = "ready"
    await db_session.flush()

    await jobs.invalidate(db_session, question.id)

    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "ready"


# --- 读取状态 ---------------------------------------------------------------


async def test_detail_reports_pending_without_any_run(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)

    state = await jobs.detail(db_session, question)

    assert state["status"] == "pending"
    assert state["run"] is None
    assert state["index_status"] == "unavailable"
    assert state["index_error"] is None
    assert state["version"] == question.version
    assert state["question_id"] == str(question.id)
    assert state["settings_url"] == "/settings/models"


async def test_detail_is_stale_when_question_text_changed(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    run = await enqueue(db_session, question, key=uuid.uuid4().hex)
    run.status = "ready"
    await db_session.flush()

    question.answer_text = "B"
    await db_session.flush()

    state = await jobs.detail(db_session, question)

    assert state["status"] == "stale"
    assert state["input_hash"] != run.input_hash


async def test_detail_is_stale_when_projection_invalidated(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    run = await enqueue(db_session, question, key=uuid.uuid4().hex)
    run.status = "ready"
    db_session.add(
        QuestionProcessingResult(
            question_id=question.id,
            run_id=run.id,
            input_hash=run.input_hash,
            valid=False,
            search_text="旧摘要",
            content_hash="b" * 64,
        )
    )
    await db_session.flush()

    state = await jobs.detail(db_session, question)

    assert state["status"] == "stale"


async def test_detail_exposes_run_and_index_state(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    run = await enqueue(db_session, question, key=uuid.uuid4().hex)
    run.status = "needs_review"
    run.result = {"retrieval_summary": "摘要"}
    db_session.add(
        QuestionProcessingResult(
            question_id=question.id,
            run_id=run.id,
            input_hash=run.input_hash,
            valid=True,
            search_text="摘要",
            content_hash="b" * 64,
            index_error="派生向量索引失败",
        )
    )
    await db_session.flush()

    state = await jobs.detail(db_session, question)

    assert state["status"] == "needs_review"
    assert state["run"]["id"] == str(run.id)
    assert state["run"]["result"] == {"retrieval_summary": "摘要"}
    assert state["run"]["protocol_version"] == jobs.SCHEMA_VERSION
    assert state["index_status"] == "unavailable"
    assert state["index_error"] == "派生向量索引失败"


async def test_run_view_includes_frozen_model_identity(db_session):
    await publish_catalog(db_session)
    question = await make_question(db_session)
    run = await enqueue(db_session, question, key=uuid.uuid4().hex)

    view = jobs.run_view(run)

    assert view["status"] == "queued"
    assert view["input_hash"] == run.input_hash
    assert view["model"] is None
    assert jobs.run_view(None) is None


# --- 解答模式：模式与思考强度冻结、默认兼容、幂等隔离 -------------------------


async def test_default_enqueue_keeps_full_mode_for_legacy_callers(db_session):
    """省略 mode 仍冻结 full，保持批量与旧客户端调用方式。"""

    await publish_catalog(db_session)
    question = await make_question(db_session)

    run = await enqueue(db_session, question)

    assert run.config_snapshot["mode"] == "full"
    assert "solution_thinking_level" not in run.config_snapshot
    assert jobs.run_view(run)["mode"] == "full"


async def test_solution_enqueue_freezes_180s_timeout_and_medium_thinking(db_session):
    """solution 冻结主模型超时 180 秒与指定思考强度，且不需要目录/量规。"""

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    question = await make_question(db_session)

    run = await enqueue(db_session, question, mode="solution", solution_thinking_level="medium")

    config = run.config_snapshot
    assert config["mode"] == "solution"
    assert config["solution_thinking_level"] == "medium"
    assert "catalog" not in config and "rubric" not in config
    parameters = config["model"]["parameters"]
    assert parameters["timeout_seconds"] == 180
    assert parameters["thinking_level"] == "medium"
    view = jobs.run_view(run)
    assert view["mode"] == "solution"
    assert view["model"]["timeout_seconds"] == 180
    assert view["model"]["thinking_level"] == "medium"


async def test_solution_enqueue_omitted_thinking_uses_policy_default(db_session):
    """省略思考强度时冻结策略默认 inherit，run_view 如实返回。"""

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    question = await make_question(db_session)

    run = await enqueue(db_session, question, mode="solution")

    parameters = run.config_snapshot["model"]["parameters"]
    assert run.config_snapshot["solution_thinking_level"] is None
    assert parameters["timeout_seconds"] == 180
    assert parameters["thinking_level"] == parameter_defaults(SOLUTION_GENERATION_PURPOSE)["thinking_level"]
    assert jobs.run_view(run)["model"]["thinking_level"] == parameters["thinking_level"]


async def test_processing_mode_and_thinking_are_isolated_by_key_and_active_run(db_session):
    """同一幂等键或活跃任务不能混用 full/solution 或不同思考强度。"""

    await publish_catalog(db_session)
    question = await make_question(db_session)
    full_key = uuid.uuid4().hex
    full = await enqueue(db_session, question, key=full_key)
    assert full.config_snapshot["mode"] == "full"

    for kwargs in (
        {"key": full_key, "mode": "solution"},
        {"key": full_key, "mode": "solution", "solution_thinking_level": "medium"},
        {"key": uuid.uuid4().hex, "mode": "solution"},
    ):
        with pytest.raises(BusinessError) as excinfo:
            await enqueue(db_session, question, **kwargs)
        assert excinfo.value.code == ErrorCode.VERSION_CONFLICT

    full.status = "ready"
    await db_session.flush()
    with pytest.raises(BusinessError) as excinfo:
        await enqueue(db_session, question, key=full_key, mode="solution", solution_thinking_level="medium")
    assert excinfo.value.code == ErrorCode.VERSION_CONFLICT

    solution_key = uuid.uuid4().hex
    solution = await enqueue(
        db_session, question, key=solution_key, mode="solution", solution_thinking_level="medium"
    )
    assert solution.id != full.id
    assert solution.config_snapshot["mode"] == "solution"
    replay = await enqueue(
        db_session, question, key=solution_key, mode="solution", solution_thinking_level="medium"
    )
    assert replay.id == solution.id

    for kwargs in (
        {"key": solution_key, "mode": "solution"},
        {"key": solution_key, "mode": "full"},
        {"key": solution_key, "mode": "solution", "solution_thinking_level": None},
    ):
        with pytest.raises(BusinessError) as excinfo:
            await enqueue(db_session, question, **kwargs)
        assert excinfo.value.code == ErrorCode.VERSION_CONFLICT

    reused = await enqueue(
        db_session,
        question,
        key=uuid.uuid4().hex,
        mode="solution",
        solution_thinking_level="medium",
    )
    assert reused.id == solution.id
    with pytest.raises(BusinessError) as excinfo:
        await enqueue(
            db_session,
            question,
            key=uuid.uuid4().hex,
            mode="solution",
            solution_thinking_level=None,
        )
    assert excinfo.value.code == ErrorCode.VERSION_CONFLICT


async def test_run_view_defaults_legacy_config_to_full_and_missing_model_fields_to_none(db_session):
    """历史任务缺 mode/超时/思考强度时仍可读：mode 默认 full，缺省字段为 None。"""

    question = await make_question(db_session)
    legacy = QuestionProcessingRun(
        question_id=question.id,
        idempotency_key=uuid.uuid4().hex,
        trace_id="legacy-trace",
        input_hash="a" * 64,
        input_snapshot={"stem": "旧题面"},
        config_snapshot={
            "protocol_version": jobs.SCHEMA_VERSION,
            "model": {
                "model_name": "legacy-model",
                "config_version": 3,
                "process_policy_version": 2,
                "parameters": {},
            },
        },
        status="ready",
    )
    db_session.add(legacy)
    await db_session.flush()

    view = jobs.run_view(legacy)

    assert view["mode"] == "full"
    assert view["model"] == {
        "model_name": "legacy-model",
        "config_version": 3,
        "process_policy_version": 2,
        "timeout_seconds": None,
        "thinking_level": None,
    }

    other = await make_question(db_session)
    no_model = QuestionProcessingRun(
        question_id=other.id,
        idempotency_key=uuid.uuid4().hex,
        trace_id="legacy-trace-2",
        input_hash="b" * 64,
        input_snapshot={"stem": "旧题面"},
        config_snapshot={"protocol_version": jobs.SCHEMA_VERSION},
        status="ready",
    )
    db_session.add(no_model)
    await db_session.flush()
    assert jobs.run_view(no_model)["mode"] == "full"
    assert jobs.run_view(no_model)["model"] is None
