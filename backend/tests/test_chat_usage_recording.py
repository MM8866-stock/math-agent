"""生产对话调用的用量写入：成功、失败与写入异常都不影响业务结果。"""

import json
import uuid
from datetime import date, datetime, timezone
from unittest.mock import call, patch

import httpx
import pytest
from sqlalchemy import select

from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.services.imports.llm_question_split import (
    SplitModelCall,
    split_markdown_with_model,
)
from app.services.settings import usage_accounting
from app.services.settings.model_providers import ModelProviderHttpGateway
from app.services.settings.usage_accounting import ModelCallContext, model_task

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
MODEL = "codex-aeon/gpt-6.2-astra"
BODY_MARKER = "MARKER-正文-9f3a"


class LocalResolver:
    """把任意域名固定解析到本机的假解析器。"""

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        return ("127.0.0.1",)


@pytest.fixture
def usage_sessions(sync_session_factory, clean_business_tables):
    return sync_session_factory


def _seed_model(factory):
    """建一个服务商与已配置模型，返回服务商 id。"""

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
            )
        )
        db.commit()
        return provider.id


def _gateway(factory, handler) -> ModelProviderHttpGateway:
    return ModelProviderHttpGateway(
        resolver=LocalResolver(), transport=httpx.MockTransport(handler), runtime_session_factory=factory
    )


def _chat_payload(content: str, usage: dict | None = None) -> dict:
    body: dict = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        body["usage"] = usage
    return body


async def _chat(gateway, *, context=None, model: str = MODEL):
    return await gateway.chat(
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-secret-value",
        model=model,
        messages=[{"role": "user", "content": BODY_MARKER}],
        context=context,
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


async def test_successful_chat_records_tokens_and_identity(usage_sessions, client):
    """成功调用写一行：保留上游用量和业务标识。"""

    provider_id = _seed_model(usage_sessions)
    task_id = uuid.uuid4()
    binding_id = uuid.uuid4()
    gateway = _gateway(usage_sessions, lambda _: httpx.Response(200, json=_chat_payload(
        "{}", {"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500}
    )))
    payload = await _chat(
        gateway,
        context=ModelCallContext(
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
    assert row.cost_micros == 186882
    assert row.cost_catalog_date == date(2026, 12, 10)
    assert row.usage_estimated is False
    assert (row.provider_id, row.binding_id, row.task_id) == (
        provider_id,
        binding_id,
        task_id,
    )
    assert row.duration_ms >= 0
    assert row.model == MODEL
    response = await client.get("/api/v1/settings/model-usage/calls")
    assert response.status_code == 200
    item, = response.json()["items"]
    assert item["cost_micros"] == 186882
    assert item["cost_catalog_date"] == "2026-12-10"
    assert (item["attempt_id"], item["task_id"], item["total_tokens"]) == (str(row.attempt_id), str(task_id), 1500)


async def test_upstream_error_records_row_and_reraises(usage_sessions):
    """上游 502 也写一行：状态保留错误类别，token 与费用为空，异常原样抛出。"""

    provider_id = _seed_model(usage_sessions)
    gateway = _gateway(usage_sessions, lambda request: httpx.Response(502, json={"error": "upstream"}))
    with pytest.raises(httpx.HTTPStatusError):
        await _chat(
            gateway,
            context=ModelCallContext(purpose="question_extract_vision", provider_id=provider_id),
        )
    rows = _rows(usage_sessions)
    assert len(rows) == 1
    row = rows[0]
    assert row.status == "upstream_http_5xx"
    assert (row.input_tokens, row.output_tokens, row.token_usage) == (None, None, None)
    assert row.cost_micros is None
    assert row.usage_estimated is True


async def test_chat_without_task_is_still_visible(usage_sessions):
    """独立调用没有任务也要留在全局明细。"""

    gateway = _gateway(usage_sessions, lambda request: httpx.Response(200, json=_chat_payload("{}")))
    await _chat(gateway)
    row, = _rows(usage_sessions)
    assert (row.status, row.task_id, row.token_usage) == ('succeeded', None, None)


async def test_recording_failure_does_not_break_chat(usage_sessions, monkeypatch):
    """记录器自身抛错时 chat 仍返回结果，只留一条不含正文的 warning。

    这里直接断言 logger 的调用参数：测试进程跑过 alembic 后 `fileConfig` 会禁用
    既有 logger，用 caplog 看不到这条 warning。
    """

    def broken_persist(factory, rows):
        raise RuntimeError("database is gone")

    monkeypatch.setattr(usage_accounting, "_persist", broken_persist)
    gateway = _gateway(
        usage_sessions,
        lambda request: httpx.Response(
            200, json=_chat_payload("{}", {"prompt_tokens": 5, "completion_tokens": 5})
        )
    )
    with patch.object(usage_accounting.logger, "warning") as warning:
        payload = await _chat(
            gateway, context=ModelCallContext(purpose="question_layout", task_id=uuid.uuid4())
        )
    assert payload["choices"][0]["message"]["content"] == "{}"
    assert warning.call_args == call("Model call record unavailable (%s)", "RuntimeError")
    assert "sk-secret-value" not in str(warning.call_args)


async def test_recorded_row_never_contains_request_or_response_body(usage_sessions):
    """明细里只有计数与标识：请求正文与回复正文都不落库。"""

    provider_id = _seed_model(usage_sessions)
    gateway = _gateway(
        usage_sessions,
        lambda request: httpx.Response(
            200,
            json=_chat_payload(
                "REPLY-MARKER-7c1d", {"prompt_tokens": 3, "completion_tokens": 2}
            ),
        )
    )
    await _chat(
        gateway,
        context=ModelCallContext(purpose="question_layout", provider_id=provider_id),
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

    provider_id = _seed_model(usage_sessions)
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
    with model_task(task_id):
        chunks = split_markdown_with_model("1. 计算 1+1\n", model, gateway=_gateway(usage_sessions, handler))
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


async def test_embeddings_and_connection_tests_use_the_same_ledger(usage_sessions, client):
    replies = iter([
        {"data": [{"index": 0, "embedding": [0.5, 1.0]}], "usage": {"prompt_tokens": 4, "total_tokens": 4}},
        {"data": [], "usage": {"total_tokens": 6}},
        {"choices": [{"message": {"content": "OK"}}], "usage": {"total_tokens": 2}},
    ])
    gateway = _gateway(usage_sessions, lambda _: httpx.Response(200, json=next(replies)))
    embeddings = dict(api_url="http://127.0.0.1:3123/v1", api_key="fake", model=MODEL,
                      input_texts=["fake input"], dimensions=2, encoding_format="float")
    task_id = uuid.uuid4()
    with model_task(task_id):
        await gateway.embed(**embeddings)
        await gateway.embed(**embeddings)
    probe = await gateway.probe_chat(api_url=embeddings["api_url"], api_key="fake", model=MODEL, prompt="ping")
    assert probe.status == "success"
    first, invalid, test = _rows(usage_sessions)
    assert (first.operation, first.task_id, first.input_tokens, first.output_tokens, first.token_usage) == (
        "production_embedding", task_id, 4, None, 4
    )
    assert (invalid.status, invalid.token_usage) == ("upstream_invalid_response", 6)
    assert (test.operation, test.task_id) == ("provider_test", None)
    calls = "/api/v1/settings/model-usage/calls"
    assert (await client.get(calls)).json()["total"] == 2
    assert (await client.get(calls, params={"include_tests": True})).json()["total"] == 3


@pytest.mark.parametrize("style, payload, expected", [
    ("chat_completions", {"usage": {"prompt_tokens": False, "completion_tokens": -1}}, (None, None, None)),
    ("chat_completions", {"usage": {"total_tokens": 0}}, (None, None, 0)),
    ("responses", {"usage": {"input_tokens": 5, "output_tokens": 0,
                             "input_tokens_details": {"cached_tokens": 4}}}, (5, 0, 5)),
    ("anthropic_messages", {"usage": {"input_tokens": 5, "cache_creation_input_tokens": 2,
                                      "cache_read_input_tokens": 3, "output_tokens": 1}}, (10, 1, 11)),
    ("google_generative_ai", {"usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 4,
                                                "thoughtsTokenCount": 8, "totalTokenCount": 15}}, (3, 12, 15)),
    ("anthropic_messages", {"usage": {"input_tokens": 3, "output_tokens": 2}}, (3, 2, 5)),
    ("google_generative_ai", {"usageMetadata": {"promptTokenCount": 2, "candidatesTokenCount": 1,
                                                "totalTokenCount": 10}}, (2, 1, 10)),
])
def test_counts_preserve_protocol_totals_without_estimating(style, payload, expected):
    counts = usage_accounting.parse_usage(payload, style)
    assert (counts.input, counts.output, counts.total) == expected

async def test_simulated_transport_cannot_implicitly_write_the_runtime_database(usage_sessions):
    gateway = ModelProviderHttpGateway(
        resolver=LocalResolver(), transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_chat_payload("OK")))
    )
    with patch.object(usage_accounting, "_persist") as persist:
        result = await gateway.probe_chat(api_url="http://127.0.0.1:3123/v1", api_key="fake",
                                          model="test-model", prompt="probe")
    assert result.status == "success"
    persist.assert_not_called()
    assert _rows(usage_sessions) == []

@pytest.mark.parametrize("model,operation,n_in,n_out,total,original,expected", [
    ("qwen3.6-35b-a3b", "production_chat", 1, 1, 2, None, 13),  # 1.8 + 10.8，一次向上取整
    ("gpt-6.2-astra", "production_chat", 0, 0, 0, None, 0),
    ("gpt-6.2-astra", "production_chat", None, None, None, None, None),
    ("gpt-6.2-astra", "production_chat", 100, None, 120, None, None),
    ("gpt-6.2-astra", "production_chat", 1, 1, 2, 0, 0),
    ("gpt-6.2-astra", "production_chat", 1, 1, 2, 97, 97),
    ("gpt-6.2-astra", "production_chat", 2**63-1, 2**63-1, None, None, None),
    ("Qwen/Qwen3-Embedding-8B", "production_embedding", 10, None, 10, None, 3),
    ("Qwen/Qwen3-Embedding-8B", "production_embedding", None, None, 10, None, 3),
    ("BAAI/bge-m3", "production_embedding", 5, None, 5, None, 0),
    ("unknown/gpt-6.2-astra", "production_chat", 100, 50, 150, None, None),
])
def test_published_rates_round_once_and_keep_existing_amounts(usage_sessions, model, operation, n_in, n_out, total, original, expected):
    with usage_sessions.begin() as db:
        attempt = ModelCallAttempt(attempt_id=uuid.uuid4(), logical_call_id=uuid.uuid4(),
                                   created_at=datetime(2026, 12, 10, tzinfo=timezone.utc),
                                   provider_id=uuid.uuid4(), purpose="chat", model=model, status="succeeded",
                                   operation=operation, input_tokens=n_in, output_tokens=n_out, token_usage=total,
                                   usage_estimated=total is None, duration_ms=10, cost_micros=original)
        db.add(attempt)
        db.flush()
        db.refresh(attempt)
        assert attempt.cost_micros == expected
        tagged = expected is not None and original is None
        assert attempt.cost_catalog_date == (date(2026, 12, 10) if tagged else None)
