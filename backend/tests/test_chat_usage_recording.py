"""生产对话调用的用量写入：成功、失败与写入异常都不影响业务结果。"""

import json
import uuid
from datetime import datetime, timezone
from unittest.mock import call, patch

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.services.imports.llm_question_split import (
    SplitModelCall,
    split_markdown_with_model,
)
from app.services.settings import usage_accounting
from app.services.settings.model_providers import ModelProviderHttpGateway
from app.services.settings.usage_accounting import ChatUsageContext
from tests.conftest import TEST_DB_SYNC_URL

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
MODEL = "global:usage-test-model"
INPUT_PRICE = 1_000_000  # 1 元 / 百万 token
OUTPUT_PRICE = 4_000_000  # 4 元 / 百万 token
BODY_MARKER = "MARKER-正文-9f3a"


class LocalResolver:
    """把任意域名固定解析到本机的假解析器。"""

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        return ("127.0.0.1",)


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


def _seed_priced_model(factory, *, input_price=INPUT_PRICE, output_price=OUTPUT_PRICE):
    """建一个服务商与已定价的模型条目，返回服务商 id。"""

    with factory() as db:
        provider = ModelProvider(
            display_name=f"usage-test-{uuid.uuid4()}",
            provider_type="custom",
            api_base_url="http://127.0.0.1:3123/v1",
            api_key_ciphertext=b"ciphertext",
            api_key_mask="***-test",
            is_enabled=True,
            version=1,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        db.add(provider)
        db.flush()
        db.add(
            ModelProviderModel(
                provider_id=provider.id,
                model_id=MODEL,
                display_name=MODEL,
                input_price_per_mtok_micros=input_price,
                output_price_per_mtok_micros=output_price,
                price_updated_at=datetime.now(timezone.utc),
            )
        )
        db.commit()
        return provider.id


def _gateway(handler) -> ModelProviderHttpGateway:
    return ModelProviderHttpGateway(
        resolver=LocalResolver(), transport=httpx.MockTransport(handler), runtime_session_factory=usage_accounting.SyncSessionLocal
    )


def _chat_payload(content: str, usage: dict | None = None) -> dict:
    body: dict = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return body


async def _chat(gateway, *, usage=None, model: str = MODEL):
    return await gateway.chat(
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-secret-value",
        model=model,
        messages=[{"role": "user", "content": BODY_MARKER}],
        usage=usage,
    )


def _rows(factory) -> list[ModelCallAttempt]:
    with factory() as db:
        return list(
            db.scalars(
                select(ModelCallAttempt).order_by(
                    ModelCallAttempt.created_at, ModelCallAttempt.attempt_id
                )
            ).all()
        )


async def test_successful_chat_records_tokens_and_cost(usage_sessions):
    """成功调用写一行：输入/输出/总数与按单价算出的费用都正确。"""

    provider_id = _seed_priced_model(usage_sessions)
    task_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    gateway = _gateway(
        lambda request: httpx.Response(
            200,
            json=_chat_payload(
                "{}",
                {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
            ),
        )
    )
    payload = await _chat(
        gateway,
        usage=ChatUsageContext(
            purpose="question_split",
            provider_id=provider_id,
            binding_id=binding_id,
            task_id=task_id,
        ),
    )
    assert payload["choices"][0]["message"]["content"] == "{}"
    rows = _rows(usage_sessions)
    assert len(rows) == 1
    row = rows[0]
    assert row.operation == "production_chat"
    assert row.status == "succeeded"
    assert row.purpose == "question_split"
    assert (row.input_tokens, row.output_tokens, row.token_usage) == (1000, 500, 1500)
    assert row.cost_micros == 3000
    assert row.usage_estimated is False
    assert (row.provider_id, row.binding_id, row.task_id) == (
        provider_id,
        binding_id,
        task_id,
    )
    assert row.duration_ms >= 0
    assert row.model == MODEL


async def test_upstream_error_records_row_and_reraises(usage_sessions):
    """上游 502 也写一行：状态保留错误类别，token 与费用为空，异常原样抛出。"""

    provider_id = _seed_priced_model(usage_sessions)
    gateway = _gateway(lambda request: httpx.Response(502, json={"error": "upstream"}))
    with pytest.raises(httpx.HTTPStatusError):
        await _chat(
            gateway,
            usage=ChatUsageContext(purpose="question_extract_vision", provider_id=provider_id),
        )
    rows = _rows(usage_sessions)
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "upstream_http_5xx"
    assert (row.input_tokens, row.output_tokens, row.token_usage) == (None, None, None)
    assert row.cost_micros is None
    assert row.usage_estimated is True


async def test_chat_without_usage_context_records_nothing(usage_sessions):
    """不传用量上下文时行为与以前一致，不写任何行。"""

    gateway = _gateway(lambda request: httpx.Response(200, json=_chat_payload("{}")))
    await _chat(gateway)
    assert _rows(usage_sessions) == []


async def test_recording_failure_does_not_break_chat(usage_sessions, monkeypatch):
    """记录器自身抛错时 chat 仍返回结果，只留一条不含正文的 warning。

    这里直接断言 logger 的调用参数：测试进程跑过 alembic 后 `fileConfig` 会禁用
    既有 logger，用 caplog 看不到这条 warning。
    """

    def broken_session_factory():
        raise RuntimeError("database is gone")

    monkeypatch.setattr(usage_accounting, "SyncSessionLocal", broken_session_factory)
    gateway = _gateway(
        lambda request: httpx.Response(
            200, json=_chat_payload("{}", {"prompt_tokens": 5, "completion_tokens": 5})
        )
    )
    with patch.object(usage_accounting.logger, "warning") as warning:
        payload = await _chat(
            gateway, usage=ChatUsageContext(purpose="question_layout", task_id=uuid.uuid4())
        )
    assert payload["choices"][0]["message"]["content"] == "{}"
    assert warning.call_args == call("model usage record failed: %s", "RuntimeError")
    assert "sk-secret-value" not in str(warning.call_args)


async def test_recorded_row_never_contains_request_or_response_body(usage_sessions):
    """明细里只有计数与标识：请求正文与回复正文都不落库。"""

    provider_id = _seed_priced_model(usage_sessions)
    gateway = _gateway(
        lambda request: httpx.Response(
            200,
            json=_chat_payload(
                "REPLY-MARKER-7c1d", {"prompt_tokens": 3, "completion_tokens": 2}
            ),
        )
    )
    await _chat(
        gateway,
        usage=ChatUsageContext(purpose="question_layout", provider_id=provider_id),
    )
    rows = _rows(usage_sessions)
    assert len(rows) == 1
    dumped = json.dumps(
        {column.name: str(getattr(rows[0], column.name)) for column in rows[0].__table__.columns}
    )
    assert BODY_MARKER not in dumped
    assert "REPLY-MARKER-7c1d" not in dumped
    assert "sk-secret-value" not in dumped
    assert not {"messages", "prompt", "response", "content", "usage_json"} & {
        column.name for column in rows[0].__table__.columns
    }


def test_split_retry_records_one_row_per_attempt_sharing_logical_call_id(usage_sessions):
    """切题窗口重试两次写两行：同一 logical_call_id，任务与用途正确。"""

    provider_id = _seed_priced_model(usage_sessions)
    task_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    reply = {
        "questions": [
            {
                "question_no": "1",
                "start": "L000001",
                "end": "L000001",
                "stem_text": "1. 计算 1+1",
                "options_json": {},
                "answer_text": None,
                "solution_text": None,
                "question_type": "unknown",
                "source_block_ids": [],
                "source_pages": [],
                "is_complete": True,
                "problems": [],
                "confidence": 0.9,
            }
        ],
        "window_problems": [],
    }
    responses = [
        httpx.Response(502, json={"error": "upstream"}),
        httpx.Response(
            200,
            json=_chat_payload(
                json.dumps(reply, ensure_ascii=False),
                {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30},
            ),
        ),
    ]

    def handler(request):
        return responses.pop(0)

    model = SplitModelCall(
        binding_id=binding_id,
        config_version=1,
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-secret-value",
        api_style="chat_completions",
        custom_headers={},
        model_name=MODEL,
        temperature=0.0,
        top_p=1.0,
        max_output_tokens=4096,
        timeout_seconds=30.0,
        max_attempts=2,
        max_input_chars=24000,
        response_format="json_object",
        api_path="/chat/completions",
        provider_id=provider_id,
        revision_id=revision_id,
    )
    chunks = split_markdown_with_model(
        "1. 计算 1+1\n", model, gateway=_gateway(handler), task_id=task_id
    )
    assert [chunk.content_markdown for chunk in chunks] == ["1. 计算 1+1"]
    rows = _rows(usage_sessions)
    assert len(rows) == 2
    assert {row.logical_call_id for row in rows} == {rows[0].logical_call_id}
    assert [row.status for row in rows] == ["upstream_http_5xx", "succeeded"]
    assert {row.purpose for row in rows} == {"question_split"}
    assert {row.task_id for row in rows} == {task_id}
    assert {row.provider_id for row in rows} == {provider_id}
    assert {row.revision_id for row in rows} == {revision_id}
    assert {row.binding_id for row in rows} == {binding_id}
    assert rows[1].token_usage == 30
