"""初加工执行管线：一次主分析、独立派生索引、迟到结果与失败语义。

验收依据：`docs/delivery/specs/2026-10-23-题库后台初加工第一版.md` 验收条件
2、3、4，以及独立的派生检索向量空间。初加工使用审核角色，派生向量使用向量角色。

模型出站全部用假网关；不发起真实 HTTP，不写真实用量明细。
"""

import hashlib
import json
import uuid
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.config import settings
from app.clients.split_constants import (
    QUESTION_ENRICHMENT_PURPOSE,
    QUESTION_RETRIEVAL_EMBEDDING_PURPOSE,
    REVIEW_PURPOSE,
)
from app.models import ModelBinding, ModelProvider, ModelProviderModel, ModelProviderRevision
from app.models.model_binding import ModelBindingStatus
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.models.question_metadata import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.services.question_processing import jobs
from app.services.question_processing.pipeline import execute_run
from app.services.secrets import encrypt_secret
from app.utils.errors import BusinessError

pytestmark = pytest.mark.usefixtures("clean_business_tables")

SCOPE = "hs_required"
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
    "knowledge": [{"stable_id": "hs.set.membership", "role": "core", "evidence_refs": ["stem"]}],
    "methods": [{"stable_id": "hs.methods.enumeration", "evidence_refs": ["solution"]}],
    "unmapped_concepts": [],
    "course_scope": {"applicable": [SCOPE], "uncertain": False, "explanation": "必修范围"},
    "uncertainties": [],
    "retrieval_summary": "已知两集合并求交集，用列举法找出公共元素。",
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
    chat = await seed_binding(db, REVIEW_PURPOSE, model_name=model_name, supports_images=supports_images)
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


async def seed_figure(db, question, *, storage_key="figures/figure.png", write_file=True, content=b"\x89PNG\r\n\x1a\nfixture"):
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
            position=1,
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


async def enqueue(db, question, *, key=None):
    return await db.run_sync(
        lambda sync: jobs.enqueue_sync(sync, question, idempotency_key=key or uuid.uuid4().hex)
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
    assert queued.config_snapshot["model"]["role"] == REVIEW_PURPOSE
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
    await seed_binding(db_session, REVIEW_PURPOSE)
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
    queued = await enqueue(db_session, question)
    gateway = FakeGateway()

    status = await run(db_session, queued.id, gateway)

    assert status == "failed"
    refreshed = await db_session.get(QuestionProcessingRun, queued.id)
    assert refreshed.error_code == "subject_unsupported"
    assert gateway.chat_calls == []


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
            ProcessPolicy.purpose == REVIEW_PURPOSE,

        )
    )
    assert policy is not None
    assert queued.config_snapshot["model"]["process_policy_version"] == policy.version
    assert queued.config_snapshot["model"]["parameters"]["prompt_version"] == "question-enrichment-v1"


async def test_business_error_from_semantic_query_is_not_keyword_fallback(db_session):
    """语义入口未配置时明确失败，不回退关键词（验收条件 5）。"""

    from app.services.question_processing.search import semantic_query
    from app.utils.errors import ErrorCode

    with pytest.raises(BusinessError) as excinfo:
        await semantic_query(db_session, "求交集")

    assert excinfo.value.code == ErrorCode.QUESTION_RETRIEVAL_MODEL_UNAVAILABLE
    assert "配置" in excinfo.value.message
