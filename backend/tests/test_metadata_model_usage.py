"""元数据用途注册、草稿 json_object 约束与用量明细/任务列表。

用量行经真实 `ModelProviderHttpGateway.chat`（httpx MockTransport 假上游）写入测试库；
未定价模型的费用必须是 None，而不是 0。
"""

import uuid
import httpx
import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.clients.split_constants import (
    CHAT_CHANNEL_PURPOSES,
    CHAT_PURPOSES,
    METADATA_ANALYZE_PURPOSE,
    METADATA_PURPOSES,
    METADATA_REVIEW_PURPOSE,
)
from app.models.model_binding import ModelBinding
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.model_provider_revision import ModelProviderRevision
from app.schemas.settings import MetadataChatDraftCreate, MetadataChatParameters
from app.services.settings import usage_accounting
from app.services.settings.model_bindings import _CHAT_VERSION_LOCKS
from app.services.settings.model_usage import get_usage_task_detail, list_usage_tasks
from app.services.settings.usage_accounting import (
    PRODUCTION_PURPOSES,
    ChatUsageContext,
)
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_chat_usage_recording import LocalResolver, _chat, _chat_payload, _rows
from tests.test_question_metadata_concurrency import (
    OPERATOR,
    enable_metadata,
    make_question,
    start_run,
)

CHAT_MODEL = "metadata-chat-model"


@pytest.fixture
def usage_sessions(monkeypatch, clean_business_tables):
    """把用量记录器指向测试库，避免写进开发库。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(usage_accounting, "SyncSessionLocal", factory)
    try:
        yield factory
    finally:
        engine.dispose()


def _gateway(handler) -> object:
    from app.services.settings.model_providers import ModelProviderHttpGateway

    return ModelProviderHttpGateway(
        resolver=LocalResolver(), transport=httpx.MockTransport(handler), runtime_session_factory=usage_accounting.SyncSessionLocal
    )


async def _seed_chat_provider(db) -> ModelProvider:
    provider = ModelProvider(
        display_name=f"metadata-usage-{uuid.uuid4().hex[:8]}",
        provider_type="custom",
        api_base_url="http://127.0.0.1:3123/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=OPERATOR.user_id,
        updated_by=OPERATOR.user_id,
    )
    db.add(provider)
    await db.flush()
    db.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            model_configs=[],
            created_by=OPERATOR.user_id,
        )
    )
    db.add(
        ModelProviderModel(
            provider_id=provider.id,
            model_id=CHAT_MODEL,
            display_name="元数据对话模型",
            supports_chat=True,
            supports_images=False,
            is_configured=True,
        )
    )
    await db.flush()
    return provider


def test_metadata_purposes_are_registered_on_the_chat_channel():
    assert set(METADATA_PURPOSES) <= set(PRODUCTION_PURPOSES)
    assert set(METADATA_PURPOSES) <= set(CHAT_CHANNEL_PURPOSES)
    # 切题/裁剪集合保持不变：元数据用途不能改变切题逻辑的成员判定。
    assert not set(METADATA_PURPOSES) & set(CHAT_PURPOSES)
    assert (
        _CHAT_VERSION_LOCKS[METADATA_ANALYZE_PURPOSE]
        == 6_210_024_009
        and _CHAT_VERSION_LOCKS[METADATA_REVIEW_PURPOSE] == 6_210_024_010
    )
    assert len(set(_CHAT_VERSION_LOCKS.values())) == len(_CHAT_VERSION_LOCKS)
    # 参数契约固定 json_object，不能靠调用方自觉。
    parameters = MetadataChatParameters()
    assert parameters.response_format == "json_object"
    assert parameters.prompt_version == "metadata-v1"
    assert parameters.max_input_chars >= 32_000
    with pytest.raises(ValidationError):
        MetadataChatParameters(response_format="text")
    assert MetadataChatDraftCreate(
        provider_id=uuid.uuid4(), model_name="test-model"
    ).parameters.response_format == "json_object"


async def test_metadata_binding_draft_is_listed_and_rejects_text_output(
    client, db_session, monkeypatch
):
    provider = await _seed_chat_provider(db_session)

    listed = await client.get("/api/v1/settings/model-bindings")
    assert listed.status_code == 200
    purposes = [item["purpose"] for item in listed.json()]
    assert set(METADATA_PURPOSES) <= set(purposes)

    created = await client.post(
        f"/api/v1/settings/model-bindings/{METADATA_ANALYZE_PURPOSE}/drafts",
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert created.status_code == 201, created.text
    body = created.json()
    assert body["purpose"] == METADATA_ANALYZE_PURPOSE
    assert body["status"] == "draft"
    assert body["parameters"]["response_format"] == "json_object"
    assert body["parameters"]["prompt_version"] == "metadata-v1"

    review = await client.post(
        f"/api/v1/settings/model-bindings/{METADATA_REVIEW_PURPOSE}/drafts",
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert review.status_code == 201
    assert review.json()["parameters"]["response_format"] == "json_object"

    rejection = await client.post(
        f"/api/v1/settings/model-bindings/{METADATA_ANALYZE_PURPOSE}/drafts",
        json={
            "provider_id": str(provider.id),
            "model_name": CHAT_MODEL,
            "parameters": {"response_format": "text"},
        },
    )
    assert rejection.status_code == 422

    unknown_purpose = await client.post(
        "/api/v1/settings/model-bindings/unknown_purpose/drafts",
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert unknown_purpose.status_code == 404
    binding = await db_session.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == METADATA_ANALYZE_PURPOSE
        )
    )
    assert binding is not None and binding.is_enabled is True


async def test_metadata_usage_row_and_task_detail_join(
    usage_sessions, db_session, monkeypatch
):
    enable_metadata(monkeypatch)
    question = await make_question(db_session)
    run = await start_run(db_session, question, key="usage-detail")
    await db_session.commit()

    provider = await _seed_chat_provider(db_session)
    provider_id = provider.id
    await db_session.commit()
    binding_id = uuid.uuid4()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=_chat_payload(
                "{}",
                {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            ),
        )

    gateway = _gateway(handler)
    await _chat(
        gateway,
        model=CHAT_MODEL,
        usage=ChatUsageContext(
            purpose=METADATA_ANALYZE_PURPOSE,
            provider_id=provider_id,
            binding_id=binding_id,
            task_id=run.id,
        ),
    )

    rows = _rows(usage_sessions)
    assert len(rows) == 1
    row = rows[0]
    assert row.purpose == METADATA_ANALYZE_PURPOSE
    assert row.task_id == run.id
    assert row.operation == "production_chat"
    assert row.status == "succeeded"
    assert (row.input_tokens, row.output_tokens, row.token_usage) == (1000, 500, 1500)
    # 未定价模型必须显示为未知（None），不能写成 0。
    assert row.cost_micros is None
    assert (row.provider_id, row.binding_id) == (provider_id, binding_id)

    # 任务明细与列表都要能显示元数据任务（新增的 run/questions outer join）。
    detail = await get_usage_task_detail(db_session, task_id=run.id)
    task = detail["task"]
    assert task["task_exists"] is True
    assert task["status"] == "queued"
    assert str(question.question_number) in task["title"]
    assert "元数据分析" in task["title"]
    assert [item["purpose"] for item in detail["by_purpose"]] == [
        METADATA_ANALYZE_PURPOSE
    ]
    assert [item["label"] for item in detail["by_purpose"]] == ["元数据分析模型"]
    assert len(detail["calls"]) == 1
    assert detail["calls"][0]["cost_micros"] is None
    assert detail["calls"][0]["label"] == "元数据分析模型"

    listing = await list_usage_tasks(
        db_session, window="all", include_tests=False, sort="recent", page=1, page_size=20
    )
    assert listing["total"] == 1
    assert listing["items"][0]["task_id"] == run.id
    assert listing["items"][0]["task_exists"] is True
