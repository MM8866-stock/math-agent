"""初加工执行管线：一次主分析、独立派生索引、迟到结果与失败语义。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md` 验收条件
2、3、4，以及独立的派生检索向量空间。初加工使用审核角色，派生向量使用向量角色。

模型出站全部用假网关；不发起真实 HTTP，不写真实用量明细。
"""

import hashlib
import json
import logging
import uuid
from pathlib import Path

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.config import settings
from app.clients.split_constants import (
    QUESTION_ENRICHMENT_PURPOSE,
    QUESTION_RETRIEVAL_EMBEDDING_PURPOSE,
    SOLUTION_GENERATION_PURPOSE,
)
from app.models import ModelBinding, ModelProvider, ModelProviderModel, ModelProviderRevision
from app.models.model_binding import ModelBindingStatus
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.models.question_metadata import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.publishing import publish_rubric_seed
from app.services.question_processing import jobs
from app.services.question_processing.pipeline import SOLUTION_SYSTEM, SYSTEM, execute_run, model_request
from app.services.settings.usage_accounting import BeforeModelSendTimeout
from app.services.secrets import encrypt_secret
from app.utils.errors import BusinessError
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)


@pytest.fixture(autouse=True)
def _isolated_database(request):
    if "db_session" in request.fixturenames:
        request.getfixturevalue("committed_case")

SCOPE = "hs_required"
RUBRIC_KEY = "hs_math_rubric_v1"
OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
CATALOG = {
    "hs.set.membership": {
        "stable_id": "hs.set.membership",
        "name": "集合的运算",
        "category": "knowledge",
        "course_scope": SCOPE,
        "description": "集合的运算",
    },
    "hs.methods.enumeration": {
        "stable_id": "hs.methods.enumeration",
        "name": "列举法",
        "category": "method",
        "course_scope": SCOPE,
        "description": "列举法",
    },
}

VALID_CARD = {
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
    "methods": [{"stable_id": "hs.methods.enumeration", "evidence_refs": ["solution"]}],
    "unmapped_concepts": [],
    "course_scope": {"applicable": [SCOPE], "uncertain": False, "explanation": "必修范围"},
    "uncertainties": [],
    "retrieval_summary": "已知两集合并求交集，用列举法找出公共元素。",
}

SOLUTION_CARD = {
    key: VALID_CARD[key]
    for key in (
        "completeness",
        "meaning",
        "steps",
        "turning_points",
        "final_answer",
        "uncertainties",
        "retrieval_summary",
    )
}


class FakeGateway:
    """假网关：chat 与 embed 分开预设响应，并记录每次出站参数。"""

    def __init__(self, *, chat=None, embed=None):
        self.chat_responses = list(chat or [])
        self.embed_responses = list(embed or [])
        self.chat_calls: list[dict] = []
        self.embed_calls: list[dict] = []

    async def chat(self, **kwargs):
        self.chat_calls.append(kwargs)
        if not self.chat_responses:
            raise AssertionError("unexpected extra chat call")
        item = self.chat_responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"choices": [{"message": {"content": json.dumps(item, ensure_ascii=False)}}]}

    async def embed(self, **kwargs):
        self.embed_calls.append(kwargs)
        if not self.embed_responses:
            raise AssertionError("unexpected extra embed call")
        item = self.embed_responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return {"data": [{"embedding": item}]}


def vector(seed: float = 1.0) -> list[float]:
    return [seed] + [0.0] * 1023


async def make_question(db, *, subject="math"):
    from app.models import Question, QuestionQuality, QuestionType

    question = Question(
        question_type=QuestionType.subjective,
        stem_text="已知集合 A={1,2}，B={2,3}，求 A∩B。",
        options_json={"A": "{2}", "B": "{1,3}"},
        answer_text="A",
        solution_text="由交集定义直接列举公共元素。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject=subject,
        quality_status=QuestionQuality.active,
    )
    db.add(question)
    await db.flush()
    return question


async def seed_catalog(db, catalog=None):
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
    for stable_id, entry in (catalog or CATALOG).items():
        db.add(
            MetadataTaxonomyEntry(
                taxonomy_version_id=version.id,
                stable_id=stable_id,
                name=entry["name"],
                category=entry["category"],
                course_scope=entry["course_scope"],
                aliases=[],
                source_refs=["test"],
                description=entry["description"],
                sort_order=0,
            )
        )
    await db.flush()
    return version


async def seed_binding(db, purpose, *, model_name=None, parameters=None, supports_images=None, config_version=1):
    """为指定用途落一条生效绑定，并补上 provider model 能力行。"""

    if not settings.MODEL_SECRET_ENCRYPTION_KEY.strip():
        settings.MODEL_SECRET_ENCRYPTION_KEY = Fernet.generate_key().decode()
    provider = ModelProvider(
        display_name=f"enrichment-provider-{uuid.uuid4().hex[:8]}",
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
    name = model_name or f"test-model-{uuid.uuid4().hex[:6]}"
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
                "id": name,
                "supports_images": bool(supports_images),
                "max_output_tokens": 2048,
                "context_window": 32768,
            }
        ],
        created_by=OPERATOR_ID,
    )
    db.add(revision)
    await db.flush()
    embedding = purpose == QUESTION_EMBEDDING_PURPOSE
    if embedding and parameters is None:
        parameters = {"dimension": 1024, "encoding_format": "float", "vector_text_version": "question-v1",
                      "max_input_tokens": 8192, "timeout_seconds": 30, "api_path": "/embeddings"}
    binding = ModelBinding(
        purpose=purpose,
        status=ModelBindingStatus.active,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=name,
        parameters=dict(parameters or {}),
        embedding_version=f"question-v1:test:{uuid.uuid4().hex}",
        config_version=config_version,
        is_enabled=True,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    db.add(binding)
    db.add(
        ModelProviderModel(
            provider_id=provider.id,
            model_id=name,
            display_name=name,
            max_output_tokens=2048,
            context_window=32768,
            supports_chat=not embedding,
            supports_embeddings=embedding,
            supports_images=supports_images,
            is_configured=True,
        )
    )
    await db.flush()
    return binding


async def prepare(
    db,
    *,
    model_name=None,
    supports_images=None,
    with_embedding=True,
    embedding_parameters=None,
):
    await seed_catalog(db)
    await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key=RUBRIC_KEY))
    chat = await seed_binding(db, SOLUTION_GENERATION_PURPOSE, model_name=model_name, supports_images=supports_images)
    embedding = (
        await seed_binding(
            db,
            QUESTION_EMBEDDING_PURPOSE,
            model_name="embedding-model",
            parameters=embedding_parameters
            or {"dimension": 1024, "encoding_format": "float", "vector_text_version": "question-v1",
                      "max_input_tokens": 8192, "timeout_seconds": 30, "api_path": "/embeddings"},
        )
        if with_embedding
        else None
    )
    return chat, embedding


async def seed_figure(
    db,
    question,
    *,
    position=1,
    storage_key="figures/figure.png",
    write_file=True,
    content=b"\x89PNG\r\n\x1a\nfixture",
):
    """落一条真实附图引用（含文件与产物行），可选是否真正写入磁盘。"""

    from app.models import (
        File,
        ImportBatch,
        ImportJob,
        ImportJobStage,
        ImportJobStatus,
        ImportJobType,
        Paper,
        ProcessingArtifact,
        QuestionFigureReference,
    )

    digest = hashlib.sha256(content).hexdigest()
    batch = ImportBatch(created_by=OPERATOR_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="初加工测试试卷", source_provider="local_upload")
    db.add_all([batch, paper])
    await db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    file_record = File(
        storage_key=storage_key,
        original_filename="figure.png",
        mime_type="image/png",
        size_bytes=len(content),
        sha256=digest,
        file_type="artifact",
    )
    db.add_all([job, file_record])
    await db.flush()
    artifact = ProcessingArtifact(
        import_job_id=job.id,
        file_id=file_record.id,
        stage=ImportJobStage.mineru,
        artifact_type="mineru_image",
        artifact_version=f"1:image:{uuid.uuid4().hex[:6]}",
        checksum=digest,
    )
    db.add(artifact)
    await db.flush()
    db.add(
        QuestionFigureReference(
            question_id=question.id,
            position=position,
            artifact_id=artifact.id,
            path=storage_key,
            role="stem",
        )
    )
    await db.flush()
    if write_file:
        path = Path(settings.STORAGE_ROOT) / storage_key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    return artifact


async def enqueue(db, question, *, key=None, mode="full", solution_thinking_level=None):
    return await db.run_sync(
        lambda sync: jobs.enqueue_sync(
            sync,
            question,
            idempotency_key=key or uuid.uuid4().hex,
            mode=mode,
            solution_thinking_level=solution_thinking_level,
        )
    )


async def run(db, run_id, gateway):
    return await execute_run(db, run_id=run_id, gateway=gateway)


async def test_reindex_requires_current_preview_and_publishes_only_after_all_vectors(db_session, monkeypatch):
    from app.models import QuestionEmbedding
    from app.services.question_processing import reindex

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    assert await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()])) == "ready"
    projection = await db_session.get(QuestionProcessingResult, question.id)
    projection.embedding_space = "retrieval-v1:binding:retired"
    await db_session.commit()
    gateway = FakeGateway(embed=[RuntimeError("offline"), vector(2)])
    monkeypatch.setattr("app.services.question_processing.pipeline.get_model_http_gateway", lambda: gateway)
    plan = await reindex.reindex(db_session)
    assert plan["projection_count"] == 1 and plan["source_spaces"] == {projection.embedding_space: 1}
    with pytest.raises(BusinessError, match="重新预览"):
        await reindex.reindex(db_session, confirmation="stale")
    assert not gateway.embed_calls
    with pytest.raises(RuntimeError, match="offline"):
        await reindex.reindex(db_session, confirmation=plan["confirmation"])
    await db_session.refresh(projection)
    assert projection.embedding_space == "retrieval-v1:binding:retired"
    done = await reindex.reindex(db_session, confirmation=plan["confirmation"])
    await db_session.refresh(projection)
    assert done["status"] == "completed" and projection.embedding_space == plan["target_space"]
    assert list(projection.embedding) == vector(2)
    assert len(gateway.embed_calls) == 2
    assert not await db_session.scalar(select(QuestionEmbedding.id).where(QuestionEmbedding.question_id == question.id))
    assert (await reindex.reindex(db_session))["projection_count"] == 0


# --- 成功路径 ---------------------------------------------------------------


async def test_execute_run_persists_card_projection_and_vector(db_session):
    chat, embedding = await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    assert status == "ready"
    assert len(gateway.chat_calls) == 1
    assert len(gateway.embed_calls) == 1
    # 一次主分析：请求里带完整输入与目录，出站只走冻结模型。
    sent = json.loads(gateway.chat_calls[0]["messages"][1]["content"][0]["text"])
    assert sent["input"]["stem_text"] == question.stem_text
    assert "hs.set.membership" in sent["catalog"]
    assert gateway.chat_calls[0]["model"] == queued.config_snapshot["model"]["model_name"]
    assert queued.config_snapshot["model"]["purpose"] == QUESTION_ENRICHMENT_PURPOSE
    assert queued.config_snapshot["model"]["role"] == SOLUTION_GENERATION_PURPOSE
    assert queued.config_snapshot["model"]["binding_id"] == str(chat.id)
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.status == "ready"
    assert refreshed.generation == 1
    assert refreshed.attempts == 1
    assert refreshed.finished_at is not None
    assert refreshed.lease_expires_at is None
    assert refreshed.result["knowledge"][0]["name"] == "集合的运算"
    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.valid is True
    assert projection.embedding is not None and len(projection.embedding) == 1024
    assert projection.embedding_space == queued.config_snapshot["embedding"]["embedding_space"]
    assert queued.config_snapshot["embedding"]["purpose"] == QUESTION_RETRIEVAL_EMBEDDING_PURPOSE
    assert queued.config_snapshot["embedding"]["role"] == QUESTION_EMBEDDING_PURPOSE
    assert queued.config_snapshot["embedding"]["binding_id"] == str(embedding.id)
    assert projection.embedding_space != embedding.embedding_version
    assert projection.index_error is None
    assert "集合的运算" in projection.search_text
    assert "列举法" in projection.search_text
    assert VALID_CARD["retrieval_summary"] in projection.search_text


async def test_search_document_covers_knowledge_methods_and_turning_points(db_session):
    """全文入口必须覆盖方法、关键转折与摘要，而非只有题干。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    card = json.loads(json.dumps(VALID_CARD))
    card["turning_points"] = [
        {"description": "公共元素只有 2", "step_id": "step:1", "evidence_refs": ["solution"]}
    ]
    gateway = FakeGateway(chat=[card], embed=[vector()])

    await run(db_session, queued.id, gateway)

    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert "公共元素只有 2" in projection.search_text
    assert "列举法" in projection.search_text


async def test_needs_review_card_is_not_reported_as_ready(db_session):
    """含不确定性时必须停在待确认，不能伪装为已就绪。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    card = json.loads(json.dumps(VALID_CARD))
    card["uncertainties"] = ["题意存在歧义"]
    gateway = FakeGateway(chat=[card], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    assert status == "needs_review"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code is None
    assert refreshed.result["uncertainties"] == ["题意存在歧义"]


async def test_missing_solution_is_reported_as_needs_review(db_session):
    """缺解析时如实标注缺失字段并停在待确认（验收条件 3）。"""

    await prepare(db_session)
    question = await make_question(db_session)
    question.solution_text = None
    question.answer_text = None
    await db_session.flush()
    queued = await enqueue(db_session, question)
    card = json.loads(json.dumps(VALID_CARD))
    card["steps"] = [
        {
            "id": "step:1",
            "action": "模型推导",
            "depends_on": [],
            "prerequisites": [],
            "evidence_type": "derived",
            "evidence_refs": ["stem"],
        }
    ]
    card["methods"] = [{"stable_id": "hs.methods.enumeration", "evidence_refs": ["stem"]}]
    card["completeness"] = {
        "status": "missing",
        "reasons": [],
        "missing": ["原解析缺失", "答案缺失"],
        "conflicts": [],
    }
    gateway = FakeGateway(chat=[card], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    assert status == "needs_review"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.result["input_missing_fields"] == ["answer_text", "solution_text"]


# --- 派生索引独立于主分析 ---------------------------------------------------


async def test_embedding_failure_keeps_card_and_records_index_error(db_session):
    """派生向量失败不能推翻已成功的主分析，也不能伪造成索引可用。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[RuntimeError("embedding unavailable")])

    status = await run(db_session, queued.id, gateway)

    assert status == "ready"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.status == "ready"
    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.valid is True
    assert projection.embedding is None
    assert projection.embedding_space is None
    assert projection.index_error
    state = await jobs.detail(db_session, question)
    assert state["index_status"] == "unavailable"
    assert state["index_error"] == projection.index_error


async def test_invalid_vector_is_rejected_without_storing_it(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[[0.0] * 512])

    await run(db_session, queued.id, gateway)

    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.embedding is None
    assert projection.index_error


async def test_oversized_retrieval_text_fails_without_truncating(db_session):
    """超过冻结向量输入预算时明确失败，绝不静默截断摘要。"""

    await prepare(db_session, embedding_parameters={"max_input_tokens": 16, "timeout_seconds": 30})
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD])

    await run(db_session, queued.id, gateway)

    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.embedding is None
    assert projection.index_error
    assert gateway.embed_calls == []
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.status == "ready"


# --- 冻结配置的实时安全边界 -------------------------------------------------


async def test_disabled_provider_blocks_outbound_call(db_session):
    """停用提供方后即便快照冻结也不出站，失败原因可操作。"""

    chat_binding, _ = await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    provider = await db_session.get(ModelProvider, chat_binding.provider_id)
    provider.is_enabled = False
    await db_session.flush()
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    assert gateway.chat_calls == []
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "frozen_config_unavailable"
    assert refreshed.error_message


async def test_revoked_revision_blocks_outbound_call(db_session):
    chat_binding, _ = await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    revision = await db_session.get(ModelProviderRevision, chat_binding.provider_revision_id)
    revision.revoked_at = jobs.now()
    await db_session.flush()
    gateway = FakeGateway(chat=[VALID_CARD])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    assert gateway.chat_calls == []
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "frozen_config_unavailable"


async def test_replaced_binding_config_version_blocks_old_snapshot(db_session):
    """冻结配置被替换后旧任务不得继续使用。"""

    chat_binding, _ = await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    chat_binding.config_version = 2
    await db_session.flush()
    gateway = FakeGateway(chat=[VALID_CARD])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    assert gateway.chat_calls == []
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "frozen_config_unavailable"


async def test_unconfigured_purpose_reports_actionable_failure(db_session):
    """未配置初加工用途时给可操作状态，不影响发布。"""

    await seed_catalog(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway()

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "model_unconfigured"
    assert "配置" in refreshed.error_message
    assert gateway.chat_calls == []


async def test_missing_catalog_reports_actionable_failure(db_session):
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway()

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "catalog_unavailable"


async def test_non_math_subject_is_rejected_before_outbound(db_session):
    await prepare(db_session)
    question = await make_question(db_session, subject="physics")
    from app.utils.errors import ErrorCode

    with pytest.raises(BusinessError, match="物理题目") as rejected:
        await enqueue(db_session, question)
    assert rejected.value.code == ErrorCode.METADATA_SCOPE_UNSUPPORTED
    assert await db_session.scalar(
        select(QuestionProcessingRun.id).where(QuestionProcessingRun.question_id == question.id)
    ) is None


# --- 迟到结果与代次 ---------------------------------------------------------


async def test_late_result_from_old_generation_is_ignored(db_session):
    """旧执行代次的迟到结果不能覆盖新结果。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    await run(db_session, queued.id, gateway)
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    stale_generation = refreshed.generation

    # 模拟另一次领取把代次推进后，旧代次才回来提交。
    refreshed.generation = stale_generation + 1
    refreshed.status = "running"
    await db_session.flush()
    late_card = json.loads(json.dumps(VALID_CARD))
    late_card["retrieval_summary"] = "迟到结果"
    from app.services.question_processing.pipeline import finish_run

    outcome = await finish_run(
        db_session, queued.id, stale_generation, card=late_card, vector=vector(0.5)
    )

    assert outcome == "ignored"
    final = await db_session.get(QuestionProcessingRun, queued.id)
    assert final.result["retrieval_summary"] == VALID_CARD["retrieval_summary"]


async def test_late_result_is_stale_when_input_changed(db_session):
    """输入已变化时迟到结果标为过期，不写投影。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    from app.services.question_processing.pipeline import claim_run, finish_run

    claimed = await claim_run(db_session, queued.id)
    assert claimed is not None
    _, generation = claimed
    question.answer_text = "B"
    await db_session.flush()

    outcome = await finish_run(db_session, queued.id, generation, card=VALID_CARD, vector=vector())

    assert outcome == "stale"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.status == "stale"
    assert refreshed.error_code == "input_changed"
    assert await db_session.get(QuestionProcessingResult, question.id) is None


async def test_repeat_claim_does_not_double_execute(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    await run(db_session, queued.id, gateway)
    again = await run(db_session, queued.id, gateway)

    assert again == "ignored"
    assert len(gateway.chat_calls) == 1


async def test_claim_bumps_generation_and_sets_lease(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    from app.services.question_processing.pipeline import claim_run

    claimed = await claim_run(db_session, queued.id)

    assert claimed is not None
    run_row, generation = claimed
    assert generation == 1
    assert run_row.status == "running"
    assert run_row.attempts == 1
    assert run_row.lease_expires_at is not None
    assert run_row.started_at is not None


async def test_expired_lease_allows_recovery(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    from app.services.question_processing.pipeline import claim_run

    first = await claim_run(db_session, queued.id)
    assert first is not None
    run_row, _ = first
    run_row.lease_expires_at = jobs.now() - __import__("datetime").timedelta(seconds=1)
    await db_session.flush()

    second = await claim_run(db_session, queued.id)

    assert second is not None
    assert second[1] == 2


async def test_recovery_exhaustion_stops_retrying(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    from app.services.question_processing.pipeline import MAX_RECOVERIES, claim_run

    queued.attempts = MAX_RECOVERIES
    queued.status = "running"
    queued.lease_expires_at = jobs.now() - __import__("datetime").timedelta(seconds=1)
    await db_session.flush()

    assert await claim_run(db_session, queued.id) is None
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.status == "failed"
    assert refreshed.error_code == "recovery_exhausted"


# --- 失败语义 ---------------------------------------------------------------


async def test_invalid_model_output_fails_run_without_projection(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[{"unexpected": "shape"}])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "processing_output_invalid"
    assert await db_session.get(QuestionProcessingResult, question.id) is None
    assert gateway.embed_calls == []


async def test_gateway_exception_is_recorded_as_generic_failure(db_session):
    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[RuntimeError("upstream exploded")])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "processing_failed"
    assert refreshed.error_message


async def test_subject_check_uses_frozen_snapshot_not_live_row(db_session):
    """执行只消费冻结快照：题目改成非数学也不改变本次出站判定。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    question.subject = "physics"
    await db_session.flush()
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    # 输入哈希已变 → 结果标为过期，但判定依据仍是快照里的 math。
    assert status in ("ready", "stale")
    assert queued.input_snapshot["subject"] == "math"


async def test_execute_run_ignores_unknown_run_id(db_session):
    await prepare(db_session)
    gateway = FakeGateway()

    assert await run(db_session, uuid.uuid4(), gateway) == "ignored"


async def test_search_text_is_not_written_into_legacy_embedding_table(db_session):
    """派生检索空间独立：不写 question_embeddings，也不改既有去重向量。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    await run(db_session, queued.id, gateway)

    from app.models import QuestionEmbedding

    rows = (
        await db_session.scalars(
            select(QuestionEmbedding).where(QuestionEmbedding.question_id == question.id)
        )
    ).all()
    assert rows == []


async def test_unconfigured_embedding_purpose_leaves_card_without_index(db_session):
    """初加工与派生向量用途独立配置：缺向量用途不能阻止主分析。"""

    await prepare(db_session, with_embedding=False)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway(chat=[VALID_CARD])

    status = await run(db_session, queued.id, gateway)

    assert status == "ready"
    assert gateway.embed_calls == []
    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection.valid is True
    assert projection.embedding is None
    assert projection.index_error


async def test_enqueue_does_not_call_models(db_session):
    """发布路径只留待办：入队阶段不得有任何模型出站。"""

    await prepare(db_session)
    question = await make_question(db_session)

    await enqueue(db_session, question)

    assert await db_session.scalar(select(QuestionProcessingResult.question_id)) is None


async def test_missing_figure_asset_fails_without_silent_drop(db_session):
    """题目含附图但磁盘资产缺失时明确失败，不静默丢图（验收条件 3）。"""

    await prepare(db_session, supports_images=True)
    question = await make_question(db_session)
    # 引用与产物行齐备，但存储文件不存在：真实的资产缺失形态。
    await seed_figure(db_session, question, storage_key="figures/missing.png", write_file=False)
    queued = await enqueue(db_session, question)
    assert queued.input_snapshot["figures"], "附图必须进入冻结快照"
    gateway = FakeGateway(chat=[VALID_CARD])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code in ("metadata_image_unavailable", "processing_failed")
    assert refreshed.error_code is not None, "缺图必须落可读错误码"
    assert gateway.chat_calls == [], "缺图不得带着残缺输入出站"


async def test_model_without_image_support_fails_before_outbound(db_session):
    await prepare(db_session, supports_images=False)

    question = await make_question(db_session)
    await seed_figure(db_session, question)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway()

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "model_lacks_images"
    assert gateway.chat_calls == []


async def test_process_policy_is_frozen_into_config_snapshot(db_session):
    """流程参数与模型选择独立冻结；重新分析才采纳新配置。"""

    from app.models.process_policy import ProcessPolicy

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)

    policy = await db_session.scalar(
        select(ProcessPolicy).where(
            ProcessPolicy.purpose == SOLUTION_GENERATION_PURPOSE,

        )
    )
    assert policy is not None
    assert queued.config_snapshot["model"]["process_policy_version"] == policy.version
    assert queued.config_snapshot["model"]["parameters"]["prompt_version"] == "question-enrichment-v2"


async def test_business_error_from_semantic_query_is_not_keyword_fallback(db_session):
    """语义入口未配置时明确失败，不回退关键词（验收条件 5）。"""

    from app.services.question_processing.search import semantic_query
    from app.utils.errors import ErrorCode

    with pytest.raises(BusinessError) as excinfo:
        await semantic_query(db_session, "求交集")

    assert excinfo.value.code == ErrorCode.QUESTION_RETRIEVAL_MODEL_UNAVAILABLE
    assert "配置" in excinfo.value.message


# --- v2：题目详情生成、自动补全与人工保护 ---------------------------------


async def _confirm_generated_metadata(db, question):
    """通过正式决策入口确认当前模型建议，返回确认后的两个指针。"""

    from app.auth.identity import Identity, UserRole
    from app.services.metadata.application import apply_decisions

    await db.refresh(question)
    decisions = [
        {
            "dimension": dimension,
            "action": "confirm",
            "assessment_id": getattr(question, f"current_{dimension}_assessment_id"),
        }
        for dimension in ("knowledge", "difficulty")
    ]
    await apply_decisions(
        db,
        question=question,
        identity=Identity(user_id=OPERATOR_ID, role=UserRole.admin),
        question_version=question.version,
        decisions=decisions,
    )
    await db.commit()
    await db.refresh(question)
    return question.current_knowledge_assessment_id, question.current_difficulty_assessment_id


async def test_successful_run_writes_generated_metadata_and_readable_state(db_session):
    """一次生成同时写入可读知识点、难度与评估历史，而不只停留在运行结果里。"""

    from app.services.metadata.queries import question_metadata_view

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)

    status = await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()]))

    assert status == "ready"
    await db_session.refresh(question)
    assert question.knowledge_review_status == "suggested"
    assert question.knowledge_applicability == "current"
    assert question.difficulty_review_status == "suggested"
    assert question.difficulty_applicability == "current"
    assert question.knowledge_points["entries"][0]["stable_id"] == "hs.set.membership"
    assert question.difficulty_score == 50
    assert question.difficulty_rubric_id is not None

    view = await question_metadata_view(db_session, question.id)
    assert view["dimensions"]["knowledge"]["auto_filled"] is True
    assert view["dimensions"]["knowledge"]["applicability"] == "current"
    assert view["dimensions"]["knowledge"]["entries"][0]["stable_id"] == "hs.set.membership"
    assert view["dimensions"]["knowledge"]["entries"][0]["name"] == "集合的运算"
    assert view["dimensions"]["difficulty"]["auto_filled"] is True
    assert view["projection"]["difficulty_score"] == 50

    state = await jobs.detail(db_session, question)
    assert state["status"] == "ready"
    result = state["run"]["result"]
    assert result["final_answer"] == {"text": "{2}", "step_ids": ["step:1"]}
    assert result["assessment_scope"] == SCOPE
    assert set(result["difficulty"]) == set(REQUIRED_DIMENSION_MAX_SCORES)


async def test_missing_answer_and_solution_are_autofilled_for_solvable_question(db_session):
    """无原答案/解析但可解：允许 analyzable 并自动补空，同时保留缺失记录与来源。"""

    import copy

    from app.services.questions.content_provenance import field_content_hash

    await prepare(db_session)
    question = await make_question(db_session)
    question.answer_text = None
    question.solution_text = None
    await db_session.flush()
    card = copy.deepcopy(VALID_CARD)
    card["steps"][0]["evidence_type"] = "derived"
    card["steps"][0]["evidence_refs"] = ["stem"]
    card["methods"][0]["evidence_refs"] = ["stem"]
    queued = await enqueue(db_session, question)

    status = await run(db_session, queued.id, FakeGateway(chat=[card], embed=[vector()]))

    assert status == "ready"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.result["input_missing_fields"] == ["answer_text", "solution_text"]
    assert refreshed.result["applied_fields"] == ["answer_text", "solution_text"]
    await db_session.refresh(question)
    assert question.answer_text == "{2}"
    assert question.solution_text == "第1步：列举公共元素"
    provenance = question.content_provenance
    assert provenance["answer"]["source"] == "ai_generated"
    assert provenance["answer"]["content_hash"] == field_content_hash("{2}")
    assert provenance["answer"]["model_name"] == queued.config_snapshot["model"]["model_name"]
    assert provenance["answer"]["review_schema"] == jobs.SCHEMA_VERSION
    assert provenance["solution"]["source"] == "ai_generated"
    assert provenance["solution"]["content_hash"] == field_content_hash("第1步：列举公共元素")
    assert (await jobs.detail(db_session, question))["status"] == "ready"


async def test_existing_answer_and_solution_are_not_overwritten(db_session):
    """已有原文和人工文本一律保留，自动填空只发生在缺失或仍归 AI 管理的字段。"""

    from app.services.questions.content_provenance import field_content_hash

    await prepare(db_session)
    question = await make_question(db_session)
    question.content_provenance = {
        "answer": {"source": "original", "content_hash": field_content_hash(question.answer_text)},
        "solution": {"source": "human", "content_hash": field_content_hash(question.solution_text)},
    }
    await db_session.flush()
    queued = await enqueue(db_session, question)

    status = await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()]))

    assert status == "ready"
    await db_session.refresh(question)
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.result["applied_fields"] == []
    assert question.answer_text == "A"
    assert question.solution_text == "由交集定义直接列举公共元素。"
    assert question.content_provenance["answer"]["source"] == "original"
    assert question.content_provenance["solution"]["source"] == "human"


async def test_confirmed_metadata_survives_same_text_regeneration(db_session):
    """同文重写：已有确认指针与人工确认状态不变。"""

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    assert await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()])) == "ready"
    knowledge_id, difficulty_id = await _confirm_generated_metadata(db_session, question)
    assert question.knowledge_review_status == "confirmed"
    assert question.knowledge_applicability == "current"

    again = await enqueue(db_session, question)
    status = await run(db_session, again.id, FakeGateway(chat=[VALID_CARD], embed=[vector()]))

    assert status == "ready"
    await db_session.refresh(question)
    assert question.current_knowledge_assessment_id == knowledge_id
    assert question.current_difficulty_assessment_id == difficulty_id
    assert question.knowledge_review_status == "confirmed"
    assert question.difficulty_review_status == "confirmed"
    assert question.knowledge_applicability == "current"
    assert question.difficulty_applicability == "current"
    assert question.knowledge_points is not None
    assert question.difficulty_score == 50


async def test_changed_solution_marks_confirmed_metadata_stale_and_keeps_pointer(db_session):
    """二次生成基于已改解答：旧确认指针保留，但适用性降为 stale 且旧投影清空。"""

    from app.services.metadata.queries import question_metadata_view

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    assert await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()])) == "ready"
    knowledge_id, difficulty_id = await _confirm_generated_metadata(db_session, question)
    assert question.difficulty_score == 50

    question.solution_text = "改用数轴观察公共元素，答案为 2。"
    await db_session.commit()
    await db_session.refresh(question)
    assert question.difficulty_score == 50, "改正文本身不直接清空已确认投影"
    again = await enqueue(db_session, question)

    status = await run(db_session, again.id, FakeGateway(chat=[VALID_CARD], embed=[vector()]))

    assert status == "ready"
    await db_session.refresh(question)
    assert question.current_knowledge_assessment_id == knowledge_id
    assert question.current_difficulty_assessment_id == difficulty_id
    assert question.knowledge_review_status == "confirmed"
    assert question.difficulty_review_status == "confirmed"
    assert question.knowledge_applicability == "stale"
    assert question.difficulty_applicability == "stale"
    assert question.knowledge_points is None
    assert question.difficulty_score is None
    view = await question_metadata_view(db_session, question.id)
    assert view["dimensions"]["knowledge"]["stale"] is True
    assert view["dimensions"]["knowledge"]["current_assessment"]["id"] == knowledge_id
    assert view["dimensions"]["difficulty"]["stale"] is True
    assert view["dimensions"]["difficulty"]["current_assessment"]["id"] == difficulty_id
    assert view["dimensions"]["knowledge"]["auto_filled"] is False


async def test_metadata_in_flight_blocks_generation_before_model_call(db_session):
    """排队后出现新的在途知识点/难度分析时，执行在出站前失败为 metadata_conflict。"""

    from app.models.question_metadata import QuestionMetadataRun

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    assert await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()])) == "ready"

    again = await enqueue(db_session, question)
    db_session.add(
        QuestionMetadataRun(
            question_id=question.id,
            question_version=question.version,
            course_scope=SCOPE,
            input_snapshot={"schema_version": 1},
            input_hash="0" * 64,
            config_snapshot={},
            status="running",
            idempotency_key=uuid.uuid4().hex,
        )
    )
    await db_session.commit()
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    status = await run(db_session, again.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, again.id)
    assert refreshed.error_code == "metadata_conflict"
    assert gateway.chat_calls == []


async def test_old_protocol_run_is_stale_and_leaves_retrieval(db_session, monkeypatch):
    """旧 v1 快照的历史任务在列表/详情显示 stale，并退出语义检索。"""

    from app.services.metadata.snapshot import canonical_hash
    from app.services.question_processing.search import semantic_query
    from app.services.questions.queries import list_questions
    from app.utils.errors import ErrorCode

    await prepare(db_session)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    assert await run(db_session, queued.id, FakeGateway(chat=[VALID_CARD], embed=[vector()])) == "ready"

    run_row = await db_session.get(QuestionProcessingRun, queued.id)
    snapshot = json.loads(json.dumps(run_row.input_snapshot))
    snapshot["schema_version"] = "question-enrichment-v1"
    run_row.input_snapshot = snapshot
    run_row.input_hash = canonical_hash(snapshot)
    await db_session.commit()

    state = await jobs.detail(db_session, question)
    assert state["status"] == "stale"

    stale = await list_questions(db_session, processing_status="stale", page_size=50)
    assert stale["total"] == 1
    assert stale["items"][0]["id"] == question.id
    assert stale["items"][0]["processing_status"] == "stale"
    ready = await list_questions(db_session, processing_status="ready", page_size=50)
    assert ready["total"] == 0

    gateway = FakeGateway(embed=[vector()])
    monkeypatch.setattr("app.services.question_processing.pipeline.get_model_http_gateway", lambda: gateway)
    with pytest.raises(BusinessError) as excinfo:
        await semantic_query(db_session, "求交集")
    assert excinfo.value.code == ErrorCode.QUESTION_RETRIEVAL_INDEX_UNAVAILABLE
    assert gateway.embed_calls == []


async def test_junior_stage_math_question_is_rejected_before_outbound(db_session):
    """初中数学不在首版范围：数学科目也必须出站前拒绝。"""

    await prepare(db_session)
    question = await make_question(db_session)
    question.stage = "初中"
    await db_session.flush()
    queued = await enqueue(db_session, question)
    gateway = FakeGateway()

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "subject_unsupported"
    assert gateway.chat_calls == []


async def test_missing_rubric_reports_actionable_failure(db_session):
    """八维难度规则缺失时不带残缺规则出站，失败原因可读。"""

    await seed_catalog(db_session)
    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    question = await make_question(db_session)
    queued = await enqueue(db_session, question)
    gateway = FakeGateway()

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "rubric_unavailable"
    assert "量规" in refreshed.error_message
    assert gateway.chat_calls == []


async def test_new_full_run_accepts_model_course_scope_differing_from_prior(db_session):
    """新 full 任务不再冻结历史范围，按模型评估的 assessment_scope 写入新 metadata_run。"""

    from app.models.question_metadata import QuestionMetadataRun
    from app.services.metadata.snapshot import canonical_hash

    await prepare(db_session)
    question = await make_question(db_session)
    payload = await db_session.run_sync(lambda sync: jobs.snapshot_sync(sync, question))
    prior_run = QuestionMetadataRun(
        question_id=question.id,
        question_version=question.version,
        course_scope="hs_required_plus_selective",
        input_snapshot=payload,
        input_hash=canonical_hash(payload),
        config_snapshot={},
        status="succeeded",
        idempotency_key=uuid.uuid4().hex,
    )
    db_session.add(prior_run)
    await db_session.commit()

    queued = await enqueue(db_session, question)
    assert queued.config_snapshot["prior_metadata_run_id"] == str(prior_run.id)
    assert queued.config_snapshot["prior_course_scope"] is None
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    assert status == "ready"
    await db_session.refresh(question)
    assert question.knowledge_points is not None
    assert question.current_knowledge_assessment_id is not None
    assert question.current_difficulty_assessment_id is not None

    latest_metadata_run = await db_session.scalar(
        select(QuestionMetadataRun)
        .where(
            QuestionMetadataRun.question_id == question.id,
            QuestionMetadataRun.id != prior_run.id,
        )
        .order_by(QuestionMetadataRun.created_at.desc())
    )
    assert latest_metadata_run is not None
    assert latest_metadata_run.status == "succeeded"
    assert latest_metadata_run.course_scope == VALID_CARD["assessment_scope"]


def test_system_prompt_specifies_difficulty_and_source_ref_rules():
    assert "allowed_source_refs" in SYSTEM
    assert "uncertain=false" in SYSTEM
    assert "uncertain=true" in SYSTEM
    assert "level=null" in SYSTEM
    assert "单个非空引用 ID" in SYSTEM
    assert "逗号" in SYSTEM
    assert 'evidence_type="source"' in SYSTEM
    assert '"derived"' in SYSTEM
    assert "figure:<position>" in SYSTEM
    assert "0-based" in SYSTEM
    assert "figure:0" in SYSTEM
    assert "figure:1" in SYSTEM


async def test_model_request_injects_allowed_source_refs_matching_snapshot(db_session):
    """model_request 注入的合法来源白名单随题面字段与 0-based 附图动态变化。"""

    await prepare(db_session, supports_images=True)

    full_question = await make_question(db_session)
    await seed_figure(db_session, full_question, position=1, storage_key="figures/full_pos1.png")
    full_run = await enqueue(db_session, full_question)
    full_payload = json.loads(model_request(full_run))
    assert full_payload["allowed_source_refs"] == ["stem", "options", "answer", "solution", "figure:1"]

    minimal_question = await make_question(db_session)
    minimal_question.options_json = None
    minimal_question.answer_text = None
    minimal_question.solution_text = None
    await db_session.flush()
    await seed_figure(db_session, minimal_question, position=0, storage_key="figures/minimal_pos0.png")
    minimal_run = await enqueue(db_session, minimal_question)
    minimal_payload = json.loads(model_request(minimal_run))
    assert minimal_payload["allowed_source_refs"] == ["stem", "figure:0"]

    card = json.loads(json.dumps(VALID_CARD))
    card["steps"][0]["evidence_type"] = "derived"
    card["steps"][0]["evidence_refs"] = ["stem", "figure:0"]
    card["methods"][0]["evidence_refs"] = ["step:1"]
    card["difficulty"]["representation_switch"]["evidence_ref"] = "figure:0"
    gateway = FakeGateway(chat=[card], embed=[vector()])

    status = await run(db_session, minimal_run.id, gateway)

    assert status == "ready"
    sent = json.loads(gateway.chat_calls[0]["messages"][1]["content"][0]["text"])
    assert sent["allowed_source_refs"] == ["stem", "figure:0"]
    assert set(sent["output_schema"]["properties"]["difficulty"]["required"]) == set(REQUIRED_DIMENSION_MAX_SCORES)


async def test_invalid_difficulty_logs_structured_diagnostics_and_fails_run(db_session, caplog, monkeypatch):
    """难度证据引用非法时记录结构化诊断日志，不改变对外错误码语义。"""

    await prepare(db_session, supports_images=True)
    question = await make_question(db_session)
    question.options_json = None
    question.answer_text = None
    question.solution_text = None
    await db_session.flush()
    await seed_figure(db_session, question, position=0, storage_key="figures/diag_pos0.png")
    queued = await enqueue(db_session, question)

    bad_card = json.loads(json.dumps(VALID_CARD))
    bad_card["steps"][0]["evidence_type"] = "derived"
    bad_card["steps"][0]["evidence_refs"] = ["stem", "figure:0"]
    bad_card["methods"][0]["evidence_refs"] = ["step:1"]
    bad_card["difficulty"]["representation_switch"]["evidence_ref"] = "figure:1"
    gateway = FakeGateway(chat=[bad_card], embed=[vector()])

    # conftest 迁移测试库时 alembic/env.py 的 fileConfig 会默认禁用已加载的模块 logger。
    pipeline_logger = logging.getLogger("app.services.question_processing.pipeline")
    monkeypatch.setattr(pipeline_logger, "disabled", False)
    with caplog.at_level(logging.WARNING, logger=pipeline_logger.name):
        status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "processing_output_invalid"
    assert "representation_switch" in refreshed.error_message
    assert "figure:1" in refreshed.error_message
    assert "figure:0" in refreshed.error_message
    assert gateway.embed_calls == []

    records = [
        record for record in caplog.records
        if getattr(record, "error_code", None) == "processing_output_invalid"
    ]
    assert len(records) == 1
    record = records[0]
    assert record.run_id == str(queued.id)
    assert record.question_id == str(question.id)
    assert record.details["reason"] == "difficulty_evidence_ref_invalid"
    assert record.details["dimension"] == "representation_switch"
    assert record.details["evidence_ref"] == "figure:1"
    assert record.details["allowed_source_refs"] == ["stem", "figure:0"]
    assert str(queued.id) in record.getMessage()
    assert str(question.id) in record.getMessage()
    assert "representation_switch" in record.getMessage()


# --- 解答模式：无目录/量规也能生成，不写教学属性 -----------------------------


async def test_solution_run_succeeds_without_catalog_or_rubric(db_session):
    """solution 不依赖目录/量规，只写解答结果与派生索引，不生成教学元数据。"""

    from app.models.question_metadata import QuestionMetadataAssessment

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    queued = await enqueue(db_session, question, mode="solution")
    assert "catalog" not in queued.config_snapshot
    assert "rubric" not in queued.config_snapshot

    gateway = FakeGateway(chat=[SOLUTION_CARD], embed=[vector()])
    status = await run(db_session, queued.id, gateway)

    assert status == "ready"
    stored = await db_session.get(QuestionProcessingRun, queued.id)
    assert set(stored.result) == set(SOLUTION_CARD) | {"input_missing_fields", "applied_fields"}
    assert stored.result["input_missing_fields"] == []
    assert stored.result["applied_fields"] == []
    projection = await db_session.get(QuestionProcessingResult, question.id)
    assert projection is not None and projection.valid is True and projection.run_id == stored.id
    assert list((await db_session.scalars(select(QuestionMetadataAssessment))).all()) == []
    await db_session.refresh(question)
    assert question.knowledge_points is None and question.difficulty_score is None
    assert question.knowledge_review_status is None and question.difficulty_review_status is None
    assert len(gateway.chat_calls) == 1 and len(gateway.embed_calls) == 1


async def test_solution_model_request_has_only_solution_inputs_and_schema(db_session):
    """解答请求只含原题输入、来源白名单和解答输出结构，不注入目录/量规/教学属性。"""

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    queued = await enqueue(db_session, question, mode="solution")

    gateway = FakeGateway(chat=[SOLUTION_CARD], embed=[vector()])
    assert await run(db_session, queued.id, gateway) == "ready"

    sent = json.loads(gateway.chat_calls[0]["messages"][1]["content"][0]["text"])
    assert set(sent) == {"input", "allowed_source_refs", "output_schema"}
    assert set(sent["input"]) == {
        "subject",
        "question_type",
        "stem_text",
        "options_json",
        "answer_text",
        "solution_text",
    }
    assert sent["input"]["stem_text"] == question.stem_text
    assert sent["input"]["answer_text"] == "A"
    assert sent["input"]["solution_text"] == "由交集定义直接列举公共元素。"
    assert sent["allowed_source_refs"] == ["stem", "options", "answer", "solution"]
    expected_solution_keys = set(SOLUTION_CARD) | {"entry", "verification", "pitfall"}
    assert set(sent["output_schema"]["properties"]) == expected_solution_keys
    assert "recheck" not in sent["output_schema"]["properties"]
    required_solution_keys = set(sent["output_schema"].get("required", []))
    assert {"entry", "verification", "pitfall"}.isdisjoint(required_solution_keys)
    assert "assessment_scope" not in sent["output_schema"]["properties"]
    assert gateway.chat_calls[0]["messages"][0]["content"] == SOLUTION_SYSTEM


async def test_solution_run_autofills_missing_answer_and_solution_without_metadata(db_session):
    """解答模式可补空答案/解析，记录缺失与补写字段，但不生成教学元数据。"""

    import copy

    from app.models.question_metadata import QuestionMetadataAssessment
    from app.services.questions.content_provenance import field_content_hash

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    question.answer_text = None
    question.solution_text = None
    await db_session.flush()
    card = copy.deepcopy(SOLUTION_CARD)
    card["steps"][0]["evidence_type"] = "derived"
    card["steps"][0]["evidence_refs"] = ["stem"]
    queued = await enqueue(db_session, question, mode="solution")

    status = await run(db_session, queued.id, FakeGateway(chat=[card], embed=[vector()]))

    assert status == "ready"
    stored = await db_session.get(QuestionProcessingRun, queued.id)
    assert stored.result["input_missing_fields"] == ["answer_text", "solution_text"]
    assert stored.result["applied_fields"] == ["answer_text", "solution_text"]
    await db_session.refresh(question)
    assert question.answer_text == "{2}"
    assert question.solution_text == "第1步：列举公共元素"
    provenance = question.content_provenance
    assert provenance["answer"]["source"] == "ai_generated"
    assert provenance["answer"]["content_hash"] == field_content_hash("{2}")
    assert provenance["solution"]["source"] == "ai_generated"
    assert provenance["solution"]["content_hash"] == field_content_hash("第1步：列举公共元素")
    assert list((await db_session.scalars(select(QuestionMetadataAssessment))).all()) == []
    assert question.knowledge_points is None and question.difficulty_score is None


async def test_solution_run_preserves_human_text_without_metadata_write(db_session):
    """解答模式不覆盖人工/原文，也不写知识点与难度。"""

    import copy

    from app.services.questions.content_provenance import field_content_hash

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    question.answer_text = "人工答案"
    question.solution_text = "人工解析"
    question.content_provenance = {
        "answer": {"source": "original", "content_hash": field_content_hash("人工答案")},
        "solution": {"source": "human", "content_hash": field_content_hash("人工解析")},
    }
    await db_session.flush()
    card = copy.deepcopy(SOLUTION_CARD)
    card["final_answer"] = {"text": "模型不同答案", "step_ids": ["step:1"]}
    queued = await enqueue(db_session, question, mode="solution")

    status = await run(db_session, queued.id, FakeGateway(chat=[card], embed=[vector()]))

    assert status == "ready"
    await db_session.refresh(question)
    assert question.answer_text == "人工答案"
    assert question.solution_text == "人工解析"
    assert question.content_provenance["answer"]["source"] == "original"
    assert question.content_provenance["solution"]["source"] == "human"
    stored = await db_session.get(QuestionProcessingRun, queued.id)
    assert stored.result["applied_fields"] == []
    assert question.knowledge_points is None and question.difficulty_score is None


async def test_solution_run_updates_ai_solution_and_marks_confirmed_metadata_stale(db_session):
    """AI 管理的解答被重新生成时更新原文，并只失效有输入哈希的已确认元数据。"""

    import copy

    from app.services.questions.content_provenance import field_content_hash

    await prepare(db_session)
    question = await make_question(db_session)
    first = await enqueue(db_session, question)
    assert await run(db_session, first.id, FakeGateway(chat=[VALID_CARD], embed=[vector()])) == "ready"
    knowledge_id, difficulty_id = await _confirm_generated_metadata(db_session, question)
    assert question.knowledge_points is not None and question.difficulty_score == 50

    question.solution_text = "旧模型解析"
    question.content_provenance = {
        **(question.content_provenance or {}),
        "solution": {"source": "ai_generated", "content_hash": field_content_hash("旧模型解析")},
    }
    await db_session.commit()
    await db_session.refresh(question)
    again = await enqueue(db_session, question, mode="solution")
    card = copy.deepcopy(SOLUTION_CARD)
    card["steps"][0]["evidence_type"] = "derived"
    card["steps"][0]["evidence_refs"] = ["stem"]

    status = await run(db_session, again.id, FakeGateway(chat=[card], embed=[vector()]))

    assert status == "ready"
    await db_session.refresh(question)
    assert question.solution_text == "第1步：列举公共元素"
    assert question.answer_text == "A"
    stored = await db_session.get(QuestionProcessingRun, again.id)
    assert stored.result["applied_fields"] == ["solution_text"]
    assert "knowledge" not in stored.result and "difficulty" not in stored.result
    assert question.current_knowledge_assessment_id == knowledge_id
    assert question.current_difficulty_assessment_id == difficulty_id
    assert question.knowledge_applicability == "stale"
    assert question.difficulty_applicability == "stale"
    assert question.knowledge_points is None and question.difficulty_score is None


@pytest.mark.parametrize(
    ("error", "expected_code", "expected_message"),
    [
        (TimeoutError("slow"), "processing_timeout", "模型响应超时，请稍后重试"),
        (httpx.ReadTimeout("slow"), "processing_timeout", "模型响应超时，请稍后重试"),
        (
            BeforeModelSendTimeout("slow"),
            "processing_send_timeout",
            "本次模型请求发送前等待超时，请稍后重试",
        ),
    ],
)
async def test_solution_main_model_timeout_is_classified(
    db_session, error, expected_code, expected_message
):
    """主模型响应超时与发送前等待超时分别归类，失败不写投影、不派生索引。"""

    await seed_binding(db_session, SOLUTION_GENERATION_PURPOSE)
    await seed_binding(db_session, QUESTION_EMBEDDING_PURPOSE, model_name="embedding-model")
    question = await make_question(db_session)
    queued = await enqueue(db_session, question, mode="solution")
    gateway = FakeGateway(chat=[error], embed=[vector()])

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    stored = await db_session.get(QuestionProcessingRun, queued.id)
    assert stored.status == "failed"
    assert stored.error_code == expected_code
    assert stored.error_message == expected_message
    assert gateway.embed_calls == []
    assert await db_session.get(QuestionProcessingResult, question.id) is None


def test_card_schema_supports_optional_teaching_notes_without_recheck():
    """新版生成 schema 支持可选 entry/verification/pitfall 且不含 recheck；v1 保持旧结构。"""

    from app.services.metadata.matrix import MATRIX_KEYS, MATRIX_VERSION
    from app.services.question_processing.schemas import (
        CARD_VERSION,
        FeatureCard,
        MatrixFeatureCard,
        SolutionCard,
        TeachingFeatureCard,
        TeachingSolutionCard,
        card_schema,
    )

    assert card_schema("solution", card_version=1) is SolutionCard
    assert card_schema("full", card_version=1) is FeatureCard
    assert card_schema("solution", card_version=CARD_VERSION) is TeachingSolutionCard
    assert card_schema("full", card_version=CARD_VERSION) is TeachingFeatureCard
    assert card_schema("full", rubric_version_key=MATRIX_VERSION, card_version=CARD_VERSION) is MatrixFeatureCard

    for schema_cls in (TeachingSolutionCard, TeachingFeatureCard, MatrixFeatureCard):
        props = schema_cls.model_json_schema()["properties"]
        assert {"entry", "verification", "pitfall"}.issubset(props)
        assert "recheck" not in props
        for note_key in ("entry", "verification", "pitfall"):
            assert not schema_cls.model_fields[note_key].is_required()

    matrix_schema = MatrixFeatureCard.model_json_schema()
    assert set(matrix_schema["properties"]["difficulty"]["required"]) == set(MATRIX_KEYS)


def test_validate_card_matrix_requires_note_and_evidence_and_rejects_recheck():
    """validate_card 在 matrix_v2 下要求三维均带非空 note 与合法依据，且拒绝 recheck。"""

    import copy

    from app.services.metadata.matrix import MATRIX_VERSION
    from app.services.metadata.snapshot import MetadataRunFailure
    from app.services.question_processing.schemas import validate_card

    snapshot = {
        "stem_text": "已知集合 A={1,2}，B={2,3}，求 A∩B。",
        "options_json": None,
        "answer_text": "{2}",
        "solution_text": "由交集定义直接列举公共元素。",
        "figures": [],
    }
    matrix_difficulty = {
        key: {
            "level": "L1",
            "uncertain": False,
            "evidence_type": "source",
            "evidence_ref": "stem",
            "note": f"{key} 评级依据",
        }
        for key in ("knowledge", "computation", "thinking")
    }

    base = copy.deepcopy(VALID_CARD)
    base["difficulty"] = copy.deepcopy(matrix_difficulty)
    base["entry"] = None
    base["verification"] = "代入验证 {2} 均在 A 与 B 中"
    validated = validate_card(
        base, catalog=CATALOG, snapshot=snapshot, mode="full", rubric_version_key=MATRIX_VERSION
    )
    assert validated["verification"] == "代入验证 {2} 均在 A 与 B 中"
    assert set(validated["difficulty"]) == {"knowledge", "computation", "thinking"}

    missing_note = copy.deepcopy(base)
    missing_note["difficulty"]["knowledge"].pop("note")
    with pytest.raises(MetadataRunFailure):
        validate_card(
            missing_note, catalog=CATALOG, snapshot=snapshot, mode="full", rubric_version_key=MATRIX_VERSION
        )

    blank_note = copy.deepcopy(base)
    blank_note["difficulty"]["computation"]["note"] = "   "
    with pytest.raises(MetadataRunFailure):
        validate_card(
            blank_note, catalog=CATALOG, snapshot=snapshot, mode="full", rubric_version_key=MATRIX_VERSION
        )

    bad_evidence = copy.deepcopy(base)
    bad_evidence["difficulty"]["thinking"]["evidence_ref"] = "step:99"
    with pytest.raises(MetadataRunFailure):
        validate_card(
            bad_evidence, catalog=CATALOG, snapshot=snapshot, mode="full", rubric_version_key=MATRIX_VERSION
        )

    with_recheck = copy.deepcopy(base)
    with_recheck["recheck"] = "不应存在的二次复核"
    with pytest.raises(MetadataRunFailure):
        validate_card(
            with_recheck, catalog=CATALOG, snapshot=snapshot, mode="full", rubric_version_key=MATRIX_VERSION
        )
