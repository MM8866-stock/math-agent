"""初加工与派生检索在共用模型角色下各自保留单次传输合同。"""

import json
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import QUESTION_ENRICHMENT_PURPOSE, REVIEW_PURPOSE, SOLUTION_GENERATION_PURPOSE
from app.config import settings
from app.models import ModelBinding, ModelProvider, ModelProviderModel, ModelProviderRevision
from app.models.model_binding import ModelBindingStatus
from app.models.process_policy import ProcessPolicy
from app.models.question_processing import QuestionProcessingResult, QuestionProcessingRun
from app.models.question_metadata import MetadataTaxonomyEntry, MetadataTaxonomyVersion
from app.schemas.process_policy import fixed_parameters, parameter_defaults
from app.schemas.settings import QuestionEmbeddingParameters
from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.publishing import publish_rubric_seed
from app.services.question_processing import jobs
from app.services.question_processing.pipeline import execute_run
from app.services.secrets import encrypt_secret
from tests.test_settings_api import (
    ADMIN_ID,
    _authorization,
    _binding_draft,
    _create_provider,
    http_client as _http_client_fixture,
)

http_client = _http_client_fixture

_uses_business_tables = pytest.mark.usefixtures("clean_business_tables")

URL = "/api/v1/settings/process-policies"
OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
SCOPE = "hs_required"
CATALOG = {
    "hs.set.membership": {
        "stable_id": "hs.set.membership",
        "name": "集合的运算",
        "category": "knowledge",
        "course_scope": SCOPE,
        "description": "集合的运算",
    },
}
VALID_CARD = {
    "completeness": {"status": "analyzable", "reasons": [], "missing": [], "conflicts": []},
    "meaning": {
        "objects": ["集合"],
        "representations": ["列举"],
        "variables": [],
        "quantifiers": [],
        "conditions": ["A={1,2}"],
        "goal": "求交集",
        "fixed_relations": [],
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
        key: {"level": "L2", "uncertain": False, "evidence_type": "source",
              "evidence_ref": "stem", "note": "由题干条件评估"}
        for key in REQUIRED_DIMENSION_MAX_SCORES
    },
    "knowledge": [{"stable_id": "hs.set.membership", "role": "core", "evidence_refs": ["stem"]}],
    "methods": [],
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
    """假网关：记录每次出站；没有预设响应时抛错，用来暴露多余调用。"""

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


# --- 流程策略：新用途固定单次，旧用途不变 -----------------------------------


def test_enrichment_policy_fixes_single_attempt():
    """初加工流程把 max_attempts 固定为 1，且它不在可编辑字段里。"""

    defaults = parameter_defaults(QUESTION_ENRICHMENT_PURPOSE)
    fixed = fixed_parameters(QUESTION_ENRICHMENT_PURPOSE)

    assert fixed["max_attempts"] == 1
    assert fixed["prompt_version"] == "question-enrichment-v2"
    assert fixed["response_format"] == "json_object"
    assert defaults["max_attempts"] == 1


def test_business_stages_keep_their_independent_attempt_budgets():
    """同一角色上的业务动作仍使用各自的默认尝试次数。"""

    assert parameter_defaults("question_split")["max_attempts"] == 2
    assert parameter_defaults("question_review")["max_attempts"] == 5
    # 区域类用途一直是单次传输，属于历史合同，本版不改。
    assert fixed_parameters("question_layout")["max_attempts"] == 1
    assert parameter_defaults("question_layout")["max_attempts"] == 1


def test_embedding_parameters_keep_original_attempt_range():
    assert QuestionEmbeddingParameters().max_attempts == 3
    assert QuestionEmbeddingParameters(max_attempts=5).max_attempts == 5


@_uses_business_tables
@pytest.mark.asyncio
async def test_review_policy_rejects_editing_attempts(http_client, db_session):
    headers = _authorization(ADMIN_ID, "admin")
    path = f"{URL}/{REVIEW_PURPOSE}"
    read = await http_client.get(path, headers=headers)
    assert read.status_code == 200, read.text
    row = read.json()
    assert row["fixed_parameters"]["max_attempts"] == 5
    assert "max_attempts" not in row["editable_fields"]
    response = await http_client.patch(
        path,
        headers=headers,
        json={"version": row["version"], "parameters": {"max_attempts": 2}},
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "PROCESS_POLICY_INVALID"
    versions = (
        await db_session.scalars(
            select(ProcessPolicy.version).where(ProcessPolicy.purpose == REVIEW_PURPOSE)
        )
    ).all()
    assert versions == [1]


@_uses_business_tables
@pytest.mark.asyncio
async def test_question_embedding_draft_still_accepts_multiple_attempts(http_client):
    """题目向量用途不受单次约束影响，仍接受既有 2—5 次配置。"""

    provider = await _create_provider(http_client)
    response = await http_client.post(
        "/api/v1/settings/model-bindings/question_embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], parameters={"max_attempts": 5}),
    )

    assert response.status_code == 201, response.text
    assert response.json()["parameters"]["max_attempts"] == 5


# --- 真实执行次数：失败也不偷偷重发 ------------------------------------------


async def _seed(db, *, chat_parameters=None, embedding_parameters=None, with_metadata=True):
    """落两个用途的绑定，返回 (chat 绑定, embedding 绑定)；可跳过目录与量规。"""

    if not settings.MODEL_SECRET_ENCRYPTION_KEY.strip():
        settings.MODEL_SECRET_ENCRYPTION_KEY = Fernet.generate_key().decode()
    if with_metadata:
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
        for stable_id, entry in CATALOG.items():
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

        await db.run_sync(lambda sync: publish_rubric_seed(sync, version_key="hs_math_rubric_v1"))
    bindings = []
    for purpose, parameters, model_name in (
        (SOLUTION_GENERATION_PURPOSE, chat_parameters, "chat-model"),
        (
            QUESTION_EMBEDDING_PURPOSE,
            {
                "dimension": 1024,
                "encoding_format": "float",
                "vector_text_version": "question-v1",
                "api_path": "/embeddings",
                "max_input_tokens": 8192,
                "timeout_seconds": 30,
                "max_attempts": 5,
                **(embedding_parameters or {}),
            },
            "embedding-model",
        ),
    ):
        provider = ModelProvider(
            display_name=f"contract-provider-{uuid.uuid4().hex[:8]}",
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
        binding = ModelBinding(
            purpose=purpose,
            status=ModelBindingStatus.active,
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name=model_name,
            parameters=dict(parameters or {}),
            embedding_version=f"retrieval-v1:{uuid.uuid4().hex}",
            config_version=1,
            is_enabled=True,
            created_by=OPERATOR_ID,
            updated_by=OPERATOR_ID,
        )
        db.add(binding)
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
        bindings.append(binding)
    return bindings


async def _enqueue(
    db,
    *,
    chat_parameters=None,
    embedding_parameters=None,
    with_metadata=True,
    mode="full",
    solution_thinking_level=None,
):
    from app.models import Question, QuestionQuality, QuestionType

    await _seed(
        db,
        chat_parameters=chat_parameters,
        embedding_parameters=embedding_parameters,
        with_metadata=with_metadata,
    )
    question = Question(
        question_type=QuestionType.subjective,
        stem_text="已知集合 A={1,2}，B={2,3}，求 A∩B。",
        answer_text="A",
        solution_text="由交集定义直接列举公共元素。",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        subject="math",
        quality_status=QuestionQuality.active,
    )
    db.add(question)
    await db.flush()
    run = await db.run_sync(
        lambda sync: jobs.enqueue_sync(
            sync,
            question,
            idempotency_key=uuid.uuid4().hex,
            mode=mode,
            solution_thinking_level=solution_thinking_level,
        )
    )
    await db.commit()
    return run


@_uses_business_tables
@pytest.mark.asyncio
async def test_chat_transport_is_sent_exactly_once_even_on_failure(db_session):
    """对话传输失败后不得自动重发：冻结单次就必须只有一次出站。"""

    run = await _enqueue(db_session)
    gateway = FakeGateway(chat=[RuntimeError("upstream exploded")])

    status = await execute_run(db_session, run_id=run.id, gateway=gateway)

    assert status == "failed"
    assert len(gateway.chat_calls) == 1, "失败后不得透明重试"
    stored = await db_session.get(QuestionProcessingRun, run.id)
    assert stored.status == "failed"
    assert stored.error_code == "processing_failed"


@_uses_business_tables
@pytest.mark.asyncio
async def test_embedding_transport_is_sent_exactly_once_even_on_failure(db_session):
    """派生向量失败同样只出站一次，且不影响已落地的特征卡。"""

    run = await _enqueue(db_session)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[RuntimeError("embedding exploded")])

    status = await execute_run(db_session, run_id=run.id, gateway=gateway)

    assert status == "ready"
    assert len(gateway.chat_calls) == 1
    assert len(gateway.embed_calls) == 1, "派生索引失败后不得透明重试"
    stored = await db_session.get(QuestionProcessingRun, run.id)
    assert stored.result is not None
    projection = await db_session.get(QuestionProcessingResult, stored.question_id)
    assert projection.valid is True and projection.index_error


@_uses_business_tables
@pytest.mark.asyncio
async def test_successful_run_uses_one_chat_and_one_embedding_call(db_session):
    """正常路径也各只发一次，单次合同不是仅对失败路径生效。"""

    run = await _enqueue(db_session)
    gateway = FakeGateway(chat=[VALID_CARD], embed=[vector()])

    status = await execute_run(db_session, run_id=run.id, gateway=gateway)

    assert status == "ready"
    assert len(gateway.chat_calls) == 1
    assert len(gateway.embed_calls) == 1
    # 业务动作的固定次数随任务冻结。
    stored = await db_session.get(QuestionProcessingRun, run.id)
    assert stored.config_snapshot["model"]["role"] == SOLUTION_GENERATION_PURPOSE
    assert stored.config_snapshot["model"]["parameters"]["max_attempts"] == 1
    assert stored.config_snapshot["model"]["process_policy_version"] is not None


@_uses_business_tables
@pytest.mark.asyncio
async def test_solution_run_uses_180s_timeout_and_medium_thinking(db_session):
    """solution 模式不需要目录/量规，出站固定 180s 并传递指定思考强度。"""

    run = await _enqueue(
        db_session,
        with_metadata=False,
        mode="solution",
        solution_thinking_level="medium",
    )
    config = run.config_snapshot
    assert config["mode"] == "solution"
    assert "catalog" not in config and "rubric" not in config
    assert config["model"]["parameters"]["timeout_seconds"] == 180
    assert config["model"]["parameters"]["thinking_level"] == "medium"

    gateway = FakeGateway(chat=[SOLUTION_CARD], embed=[vector()])
    status = await execute_run(db_session, run_id=run.id, gateway=gateway)

    assert status == "ready"
    assert gateway.chat_calls[0]["timeout_seconds"] == 180
    assert gateway.chat_calls[0]["thinking_level"] == "medium"
    stored = await db_session.get(QuestionProcessingRun, run.id)
    assert stored.result["input_missing_fields"] == []
    assert stored.result["applied_fields"] == []
    assert set(stored.result) == set(SOLUTION_CARD) | {"input_missing_fields", "applied_fields"}
    projection = await db_session.get(QuestionProcessingResult, stored.question_id)
    assert projection is not None and projection.valid is True


@_uses_business_tables
@pytest.mark.asyncio
async def test_solution_run_omits_thinking_level_when_policy_inherits(db_session):
    """未指定思考强度时沿用策略默认 inherit，不向网关传 thinking_level。"""

    run = await _enqueue(db_session, with_metadata=False, mode="solution")
    parameters = run.config_snapshot["model"]["parameters"]
    assert parameters["timeout_seconds"] == 180
    assert parameters["thinking_level"] == "inherit"

    gateway = FakeGateway(chat=[SOLUTION_CARD], embed=[vector()])
    status = await execute_run(db_session, run_id=run.id, gateway=gateway)

    assert status == "ready"
    assert gateway.chat_calls[0]["timeout_seconds"] == 180
    assert "thinking_level" not in gateway.chat_calls[0]
