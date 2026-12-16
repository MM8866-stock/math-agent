"""候选批准覆写正式题后，初加工投影与代次必须同步失效。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md`
「过期与迟到结果」——初加工输入包含题干、答案、解析、选项与规范附图；这些内容被
候选批准覆写后，旧的 ready 结论与派生全文／语义索引都必须退出有效检索，列表与详情
一致显示过期；仅仅确认质量、人工元数据而输入未变的批准不得无故失效。

模型出站全部用假网关；不发起真实 HTTP。
"""

import uuid

import pytest
from cryptography.fernet import Fernet

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import SOLUTION_GENERATION_PURPOSE
from app.config import settings
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.models.model_binding import ModelBindingStatus
from app.models.question_candidate import CandidateStatus
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.models.question_metadata import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.publishing import publish_rubric_seed
from app.services.metadata.snapshot import canonical_hash
from app.services.question_processing import jobs
from app.services.questions.queries import list_questions
from app.services.questions.review import approve_candidate
from app.services.secrets import encrypt_secret
from tests.test_question_processing_pipeline import FakeGateway, vector

pytestmark = pytest.mark.usefixtures("clean_business_tables")

OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
ADMIN = Identity(user_id=OPERATOR_ID, role=UserRole.admin)
SCOPE = "hs_required"
STEM = "已知集合 A={1,2}，B={2,3}，求 A∩B。"
SOLUTION = "由交集定义直接列举公共元素。"
ANSWER = "A"
CHANGED_SOLUTION = "先求两个集合的公共元素，再写成集合形式。"
RUBRIC_KEY = "hs_math_rubric_v1"


async def _seed_published_question(db):
    """落一道正式题、一个待审候选与它们之间的试卷关联。"""

    batch = ImportBatch(created_by=OPERATOR_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="批准覆写回归试卷", source_provider="local_upload")
    db.add_all([batch, paper])
    await db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    db.add(job)
    await db.flush()
    question = Question(
        question_type=QuestionType.subjective,
        stem_text=STEM,
        answer_text=ANSWER,
        solution_text=SOLUTION,
        content_fingerprint="1" * 64,
        subject="math",
        quality_status=QuestionQuality.active,
    )
    db.add(question)
    await db.flush()
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.subjective,
        stem_text=STEM,
        answer_text=ANSWER,
        solution_text=SOLUTION,
        content_fingerprint="2" * 64,
        status=CandidateStatus.review_required,
    )
    db.add(candidate)
    await db.flush()
    db.add(
        PaperQuestion(
            paper_id=paper.id,
            question_id=question.id,
            candidate_id=candidate.id,
            source_order=1,
            question_no="1",
            linked_by_job_id=job.id,
        )
    )
    await db.flush()
    return question, candidate


async def _seed_bindings(db):
    """落目录与初加工/派生检索绑定，使 enqueue 能冻结出可用配置。"""

    if not settings.MODEL_SECRET_ENCRYPTION_KEY.strip():
        settings.MODEL_SECRET_ENCRYPTION_KEY = Fernet.generate_key().decode()
    version = MetadataTaxonomyVersion(
        version_key=f"hs_math_{uuid.uuid4().hex[:8]}",
        subject="math",
        title="高中数学目录（测试）",
        status="published",
        course_scopes=[SCOPE],
        source_manifest={"title": "测试目录", "version": "v1", "fetched_at": "2026-10-05"},
        content_hash="a" * 64,
        published_at=jobs.now(),
    )
    db.add(version)
    await db.flush()
    db.add(
        MetadataTaxonomyEntry(
            taxonomy_version_id=version.id,
            stable_id="hs.set.membership",
            name="集合的运算",
            category="knowledge",
            course_scope=SCOPE,
            aliases=[],
            source_refs=["test"],
            description="集合的运算",
            sort_order=0,
        )
    )
    await db.flush()
    await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=RUBRIC_KEY))
    for purpose, model_name in (
        (SOLUTION_GENERATION_PURPOSE, "chat-model"),
        (QUESTION_EMBEDDING_PURPOSE, "embedding-model"),
    ):
        provider = ModelProvider(
            display_name=f"approval-provider-{uuid.uuid4().hex[:8]}",
            provider_type="openai_compatible",
            api_base_url="https://example.invalid/v1",
            api_key_ciphertext=encrypt_secret("sk-test-not-sent"),
            api_key_mask="sk-***test",
            is_enabled=True,
            version=1,
            created_by=OPERATOR_ID,
            updated_by=OPERATOR_ID,
        )
        db.add(provider)
        await db.flush()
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
                    "supports_images": False,
                    "max_output_tokens": 2048,
                    "context_window": 32768,
                }
            ],
            created_by=OPERATOR_ID,
        )
        db.add(revision)
        await db.flush()
        db.add(
            ModelBinding(
                purpose=purpose,
                status=ModelBindingStatus.active,
                provider_id=provider.id,
                provider_revision_id=revision.id,
                model_name=model_name,
                parameters={"dimension": 1024, "encoding_format": "float", "vector_text_version": "question-v1",
                      "max_input_tokens": 8192, "timeout_seconds": 30, "api_path": "/embeddings"}
                if purpose == QUESTION_EMBEDDING_PURPOSE
                else {},
                embedding_version=f"retrieval-v1:{uuid.uuid4().hex}",
                config_version=1,
                is_enabled=True,
                created_by=OPERATOR_ID,
                updated_by=OPERATOR_ID,
            )
        )
        db.add(
            ModelProviderModel(
                provider_id=provider.id,
                model_id=model_name,
                display_name=model_name,
                max_output_tokens=2048,
                context_window=32768,
                supports_images=False,
                supports_chat=purpose == SOLUTION_GENERATION_PURPOSE,
                supports_embeddings=purpose == QUESTION_EMBEDDING_PURPOSE,
                is_configured=True,
            )
        )
        await db.flush()


async def _seed_active_run_with_valid_projection(
    db, question, *, mode="full", solution_thinking_level=None
):
    """造出「已就绪投影 + 仍在活跃代次」的现场，用于观察批准后的失效。"""

    await _seed_bindings(db)
    run = await db.run_sync(
        lambda sync: jobs.enqueue_sync(
            sync,
            question,
            idempotency_key=uuid.uuid4().hex,
            mode=mode,
            solution_thinking_level=solution_thinking_level,
        )
    )
    await db.flush()
    payload = await db.run_sync(lambda sync: jobs.snapshot_sync(sync, question))
    run.input_hash = canonical_hash(payload)
    db.add(
        QuestionProcessingResult(
            question_id=question.id,
            run_id=run.id,
            input_hash=run.input_hash,
            valid=True,
            search_text="已知两集合并求交集，用列举法找出公共元素。",
            content_hash="c" * 64,
            embedding_space="retrieval-v1:space",
            embedding=[1.0] + [0.0] * 1023,
        )
    )
    await db.flush()
    return run


async def _processing_state(db, question):
    return await jobs.detail(db, question)


@pytest.mark.asyncio
async def test_approving_changed_solution_invalidates_projection_and_active_generation(db_session):
    """解析被批准覆写后，旧投影退出检索、活跃代次失效，列表与详情都显示过期。"""

    question, candidate = await _seed_published_question(db_session)
    run = await _seed_active_run_with_valid_projection(db_session, question)
    question_id, question_version = question.id, question.version
    generation_before = run.generation
    await db_session.commit()
    assert (await _processing_state(db_session, question))["status"] == "queued"

    candidate.solution_text = CHANGED_SOLUTION
    await db_session.flush()
    await approve_candidate(
        db_session, candidate=candidate, identity=ADMIN, question_version=question_version
    )
    await db_session.commit()

    projection = await db_session.get(QuestionProcessingResult, question_id)
    assert projection is not None and projection.valid is False, "旧派生投影必须退出有效检索"
    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "stale"
    assert refreshed.generation == generation_before + 1, "失效必须推进代次以阻断迟到结果"
    assert refreshed.error_code == "input_changed"
    assert refreshed.lease_expires_at is None
    assert refreshed.finished_at is not None

    question = await db_session.get(Question, question_id)
    state = await _processing_state(db_session, question)
    assert state["status"] == "stale"
    assert state["index_status"] == "unavailable"
    page = await list_questions(db_session, processing_status="stale", page_size=50)
    assert [item["id"] for item in page["items"]] == [question_id]


@pytest.mark.asyncio
async def test_approving_unchanged_content_keeps_projection_and_run(db_session):
    """输入未变的批准（仅确认质量）不得无故撤销旧结论与代次。"""

    question, candidate = await _seed_published_question(db_session)
    run = await _seed_active_run_with_valid_projection(db_session, question)
    question_id, question_version = question.id, question.version
    await db_session.commit()

    await approve_candidate(
        db_session, candidate=candidate, identity=ADMIN, question_version=question_version
    )
    await db_session.commit()

    projection = await db_session.get(QuestionProcessingResult, question_id)
    assert projection is not None and projection.valid is True, "输入未变时投影应保持有效"
    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "queued"
    assert refreshed.generation == run.generation
    assert refreshed.error_code is None


@pytest.mark.asyncio
async def test_approving_changed_answer_also_invalidates(db_session):
    """答案是初加工输入的一部分，单独改答案同样必须失效。"""

    question, candidate = await _seed_published_question(db_session)
    run = await _seed_active_run_with_valid_projection(db_session, question)
    question_id, question_version = question.id, question.version
    await db_session.commit()

    candidate.answer_text = "A∩B={2}"
    await db_session.flush()
    await approve_candidate(
        db_session, candidate=candidate, identity=ADMIN, question_version=question_version
    )
    await db_session.commit()

    projection = await db_session.get(QuestionProcessingResult, question_id)
    assert projection is not None and projection.valid is False
    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "stale"


@pytest.mark.asyncio
async def test_approving_changed_stem_invalidates_and_stops_old_text_hits(db_session):
    """题干被覆写后旧派生全文不得再命中关键词检索。"""

    question, candidate = await _seed_published_question(db_session)
    await _seed_active_run_with_valid_projection(db_session, question)
    question_id, question_version = question.id, question.version
    await db_session.commit()

    candidate.stem_text = "已知集合 A={1,2,3}，B={3,4}，求 A∩B。"
    await db_session.flush()
    await approve_candidate(
        db_session, candidate=candidate, identity=ADMIN, question_version=question_version
    )
    await db_session.commit()

    projection = await db_session.get(QuestionProcessingResult, question_id)
    assert projection is not None and projection.valid is False
    hits = await list_questions(db_session, q="列举公共元素", page_size=50)
    assert hits["items"] == [], "失效投影不得继续被关键词检索命中"


def _valid_generated_card():
    return {
        "completeness": {"status": "analyzable", "reasons": [], "missing": [], "conflicts": []},
        "meaning": {
            "objects": ["集合"],
            "representations": ["列举"],
            "variables": [],
            "quantifiers": [],
            "conditions": ["A={1,2}", "B={2,3}"],
            "goal": "求交集",
            "fixed_relations": ["A∩B⊆A"],
            "varying_relations": [],
        },
        "steps": [
            {
                "id": "step:1",
                "action": "列举公共元素",
                "depends_on": [],
                "prerequisites": [],
                "evidence_type": "source",
                "evidence_refs": ["solution"],
            }
        ],
        "turning_points": [],
        "final_answer": {"text": "{2}", "step_ids": ["step:1"]},
        "assessment_scope": SCOPE,
        "difficulty": {
            key: {
                "level": "L2",
                "uncertain": False,
                "evidence_type": "source",
                "evidence_ref": "stem",
                "note": "由题干条件评估",
            }
            for key in REQUIRED_DIMENSION_MAX_SCORES
        },
        "knowledge": [{"stable_id": "hs.set.membership", "role": "core", "evidence_refs": ["stem"]}],
        "methods": [],
        "unmapped_concepts": [],
        "course_scope": {"applicable": [SCOPE], "uncertain": False, "explanation": "必修范围"},
        "uncertainties": [],
        "retrieval_summary": "已知两集合并求交集，用列举法找出公共元素。",
    }


@pytest.mark.asyncio
async def test_approving_changed_solution_marks_generated_metadata_stale(db_session):
    """候选批准改写解析后，已生成的元数据投影失效但当前评估指针保留。"""

    from app.services.question_processing.pipeline import execute_run

    question, candidate = await _seed_published_question(db_session)
    await _seed_bindings(db_session)
    run = await db_session.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=uuid.uuid4().hex)
    )
    await db_session.commit()
    await execute_run(
        db_session,
        run_id=run.id,
        gateway=FakeGateway(chat=[_valid_generated_card()], embed=[vector()]),
    )
    await db_session.commit()
    await db_session.refresh(question)
    assert question.knowledge_applicability == "current"
    assert question.knowledge_points is not None
    assert question.difficulty_score is not None
    knowledge_id = question.current_knowledge_assessment_id
    difficulty_id = question.current_difficulty_assessment_id

    candidate.solution_text = CHANGED_SOLUTION
    await db_session.flush()
    await approve_candidate(
        db_session,
        candidate=candidate,
        identity=ADMIN,
        question_version=question.version,
    )
    await db_session.commit()
    await db_session.refresh(question)

    assert question.current_knowledge_assessment_id == knowledge_id
    assert question.current_difficulty_assessment_id == difficulty_id
    assert question.knowledge_applicability == "stale"
    assert question.difficulty_applicability == "stale"
    assert question.knowledge_points is None
    assert question.difficulty_score is None
    assert question.knowledge_review_status == "suggested"


@pytest.mark.asyncio
async def test_approving_changed_solution_invalidates_solution_mode_run(db_session):
    """解答模式任务同样在原文被批准改写后失效，不得保留过期解答投影。"""

    question, candidate = await _seed_published_question(db_session)
    run = await _seed_active_run_with_valid_projection(
        db_session, question, mode="solution", solution_thinking_level="medium"
    )
    assert run.config_snapshot["mode"] == "solution"
    question_id, question_version = question.id, question.version
    generation_before = run.generation
    await db_session.commit()

    candidate.solution_text = CHANGED_SOLUTION
    await db_session.flush()
    await approve_candidate(
        db_session, candidate=candidate, identity=ADMIN, question_version=question_version
    )
    await db_session.commit()

    projection = await db_session.get(QuestionProcessingResult, question_id)
    assert projection is not None and projection.valid is False
    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "stale"
    assert refreshed.generation == generation_before + 1
    assert refreshed.error_code == "input_changed"
    question = await db_session.get(Question, question_id)
    state = await _processing_state(db_session, question)
    assert state["status"] == "stale"
    assert state["run"]["mode"] == "solution"
    assert state["run"]["model"]["timeout_seconds"] == 180
    assert state["run"]["model"]["thinking_level"] == "medium"


@pytest.mark.asyncio
async def test_approving_unchanged_content_keeps_solution_mode_run(db_session):
    """解答模式任务在输入未变的批准下保持有效，不被无故失效。"""

    question, candidate = await _seed_published_question(db_session)
    run = await _seed_active_run_with_valid_projection(db_session, question, mode="solution")
    question_id, question_version = question.id, question.version
    await db_session.commit()

    await approve_candidate(
        db_session, candidate=candidate, identity=ADMIN, question_version=question_version
    )
    await db_session.commit()

    projection = await db_session.get(QuestionProcessingResult, question_id)
    assert projection is not None and projection.valid is True
    refreshed = await db_session.get(QuestionProcessingRun, run.id)
    assert refreshed.status == "queued"
    assert refreshed.generation == run.generation
    assert refreshed.error_code is None
