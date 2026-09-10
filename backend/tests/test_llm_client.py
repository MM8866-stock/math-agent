"""Tests for the app.llm calling layer: config fallback, parsing, metrics."""

import json

import httpx
import pytest

from app.config import settings
from app.llm import (
    ANALYZER,
    AUDITOR,
    LlmCallError,
    LlmClient,
    LlmNotConfiguredError,
    LlmResponseError,
    ModelConfig,
    SyncLlmClient,
    import_split_enabled,
    resolve_model_config,
)
from app.llm import client as llm_client_module
from app.llm.config import validate_model_config


def _make_config(**overrides) -> ModelConfig:
    base = dict(
        role="test",
        api_url="http://test/v1/chat/completions",
        api_key="test-key",
        model="test-model",
        temperature=0.0,
        max_tokens=1000,
        timeout=5,
        max_attempts=3,
    )
    base.update(overrides)
    return ModelConfig(**base)


class FakeResponse:
    def __init__(self, status_code, payload, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.text = json.dumps(payload)
        self.headers = headers or {}

    def json(self):
        return self._payload


def _success_payload(content='{"ok": true}'):
    return {
        "id": "resp_test",
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
            "prompt_tokens_details": {"cached_tokens": 4},
        },
    }


def _install_async(monkeypatch, responses, captured=None):
    """Patch httpx.AsyncClient to replay `responses` (FakeResponse or Exception)."""
    calls = {"count": 0}

    class FakeAsyncClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, url, headers=None, json=None):
            if captured is not None:
                captured.append({"url": url, "headers": headers, "json": json})
            idx = calls["count"]
            calls["count"] += 1
            item = responses[min(idx, len(responses) - 1)]
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(llm_client_module.httpx, "AsyncClient", FakeAsyncClient)
    return calls


def _install_sync(monkeypatch, responses):
    calls = {"count": 0}

    class FakeClient:
        def __init__(self, timeout=None):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def post(self, url, headers=None, json=None):
            idx = calls["count"]
            calls["count"] += 1
            item = responses[min(idx, len(responses) - 1)]
            if isinstance(item, Exception):
                raise item
            return item

    monkeypatch.setattr(llm_client_module.httpx, "Client", FakeClient)
    return calls


# --- Config resolution / fallback ---


def test_resolve_falls_back_to_default_when_role_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "LLM_API_URL", "http://default/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "default-key")
    monkeypatch.setattr(settings, "LLM_MODEL", "default-model")
    monkeypatch.setattr(settings, "LLM_ANALYZER_API_URL", "")

    config = resolve_model_config(ANALYZER)

    assert config.api_url == "http://default/v1"
    assert config.api_key == "default-key"
    assert config.model == "default-model"


def test_resolve_role_uses_own_credentials_not_default_key(monkeypatch):
    # Analyzer has its own endpoint; it must never borrow the default key.
    monkeypatch.setattr(settings, "LLM_API_URL", "http://default/v1")
    monkeypatch.setattr(settings, "LLM_API_KEY", "default-key")
    monkeypatch.setattr(settings, "LLM_ANALYZER_API_URL", "http://deepseek/v1")
    monkeypatch.setattr(settings, "LLM_ANALYZER_API_KEY", "deepseek-key")
    monkeypatch.setattr(settings, "LLM_ANALYZER_MODEL", "deepseek-v4-pro")

    config = resolve_model_config(ANALYZER)

    assert config.api_url == "http://deepseek/v1"
    assert config.api_key == "deepseek-key"
    assert config.model == "deepseek-v4-pro"


def test_resolve_auditor_empty_key_is_not_replaced_by_default(monkeypatch):
    # Local codex proxy commonly needs no key; an own endpoint must not inherit one.
    monkeypatch.setattr(settings, "LLM_API_KEY", "default-key")
    monkeypatch.setattr(settings, "LLM_AUDITOR_API_URL", "http://localhost:8080/v1")
    monkeypatch.setattr(settings, "LLM_AUDITOR_API_KEY", "")
    monkeypatch.setattr(settings, "LLM_AUDITOR_MODEL", "gpt-5.5")

    config = resolve_model_config(AUDITOR)

    assert config.api_url == "http://localhost:8080/v1"
    assert config.api_key == ""


def test_resolve_explicit_zero_temperature_not_overridden(monkeypatch):
    monkeypatch.setattr(settings, "LLM_TEMPERATURE", 0.7)
    monkeypatch.setattr(settings, "LLM_ANALYZER_API_URL", "http://deepseek/v1")
    monkeypatch.setattr(settings, "LLM_ANALYZER_TEMPERATURE", 0.0)

    config = resolve_model_config(ANALYZER)

    assert config.temperature == 0.0


def test_import_split_is_disabled_by_default(monkeypatch):
    monkeypatch.setattr(settings, "LLM_IMPORT_SPLIT_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_SPLIT_ROUTER_ENABLED", False)
    monkeypatch.setattr(settings, "__pydantic_fields_set__", set())

    assert import_split_enabled() is False


def test_import_split_legacy_setting_remains_compatible(monkeypatch):
    monkeypatch.setattr(settings, "LLM_IMPORT_SPLIT_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_SPLIT_ROUTER_ENABLED", True)
    monkeypatch.setattr(settings, "__pydantic_fields_set__", set())

    assert import_split_enabled() is True


def test_import_split_new_setting_takes_precedence(monkeypatch):
    monkeypatch.setattr(settings, "LLM_IMPORT_SPLIT_ENABLED", False)
    monkeypatch.setattr(settings, "LLM_SPLIT_ROUTER_ENABLED", True)
    monkeypatch.setattr(
        settings, "__pydantic_fields_set__", {"LLM_IMPORT_SPLIT_ENABLED"}
    )

    assert import_split_enabled() is False


# --- Config validation (catches common .env mistakes) ---


def test_validate_flags_swapped_url_and_key():
    config = _make_config(
        api_url="sk-qjnshlftlnjjat",  # key in the url slot
        api_key="https://api.siliconflow.cn/v1",  # url in the key slot
    )
    with pytest.raises(ValueError, match="API_URL looks like an API key"):
        validate_model_config(config)


def test_validate_flags_missing_completions_path():
    config = _make_config(api_url="https://api.siliconflow.cn/v1", api_key="sk-ok")
    with pytest.raises(ValueError, match="/chat/completions"):
        validate_model_config(config)


def test_validate_clean_config_has_no_problems():
    validate_model_config(_make_config())  # should not raise


# --- Async client ---


@pytest.mark.asyncio
async def test_async_complete_json_success(monkeypatch):
    _install_async(monkeypatch, [FakeResponse(200, _success_payload())])
    client = LlmClient(config=_make_config())

    completion = await client.complete_json(
        [{"role": "user", "content": "hi"}], stage="test", prompt_version="v1"
    )

    assert completion.data == {"ok": True}
    assert completion.metrics.total_tokens == 15
    assert completion.metrics.cached_tokens == 4
    assert completion.metrics.role == "test"
    assert completion.metrics.provider_request_id == "resp_test"
    assert completion.metrics.error_message is None
    assert completion.metrics.usage_json is None
    # Legacy compatibility metadata remains in-memory and omits role.
    log_dict = completion.metrics.to_log_dict(stage="test")
    assert log_dict["model"] == "test-model"
    assert "role" not in log_dict
    assert "usage_json" not in log_dict
    assert "error_message" not in log_dict


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504])
async def test_async_transient_status_is_attempted_once(monkeypatch, status_code):
    calls = _install_async(
        monkeypatch,
        [
            FakeResponse(status_code, {"error": {"message": "proxy refreshing"}}),
            FakeResponse(200, _success_payload()),
        ],
    )
    client = LlmClient(config=_make_config())

    with pytest.raises(LlmCallError) as exc_info:
        await client.complete_json([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1
    assert exc_info.value.metrics.status_code == status_code


@pytest.mark.asyncio
async def test_async_non_retryable_status_raises_with_metrics(monkeypatch):
    calls = _install_async(monkeypatch, [FakeResponse(400, {"error": {"message": "bad request"}})])
    client = LlmClient(config=_make_config())

    with pytest.raises(LlmCallError) as exc_info:
        await client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1  # 400 is not retried
    assert exc_info.value.metrics.status_code == 400
    assert exc_info.value.metrics.error_message == "LLM request failed with HTTP status 400"


@pytest.mark.asyncio
async def test_async_403_is_not_retried(monkeypatch):
    calls = _install_async(
        monkeypatch,
        [FakeResponse(403, {"error": {"message": "forbidden"}})],
    )
    client = LlmClient(config=_make_config())

    with pytest.raises(LlmCallError) as exc_info:
        await client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1
    assert exc_info.value.metrics.status_code == 403


@pytest.mark.asyncio
async def test_async_auditor_403_is_not_retried(monkeypatch):
    calls = _install_async(
        monkeypatch,
        [
            FakeResponse(403, {"error": {"message": "proxy refreshing"}}),
            FakeResponse(200, _success_payload()),
        ],
    )
    client = LlmClient(config=_make_config(role=AUDITOR))

    with pytest.raises(LlmCallError) as exc_info:
        await client.complete(
            [{"role": "user", "content": "hi"}],
            stage="test",
        )

    assert calls["count"] == 1
    assert exc_info.value.metrics.status_code == 403


@pytest.mark.asyncio
async def test_async_transport_error_is_attempted_once_and_sanitized(monkeypatch):
    calls = _install_async(
        monkeypatch,
        [httpx.ConnectError("http://private.example?token=secret"), FakeResponse(200, _success_payload())],
    )
    client = LlmClient(config=_make_config())

    with pytest.raises(LlmCallError) as exc_info:
        await client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1
    assert exc_info.value.original is None
    assert "private.example" not in str(exc_info.value)
    assert "secret" not in exc_info.value.metrics.error_message


@pytest.mark.asyncio
async def test_async_http_error_does_not_retain_response_body(monkeypatch):
    secret = "Authorization: Bearer super-secret; body=private prompt"
    calls = _install_async(monkeypatch, [FakeResponse(403, {"error": {"message": secret}})])
    client = LlmClient(config=_make_config())

    with pytest.raises(LlmCallError) as exc_info:
        await client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1
    assert secret not in str(exc_info.value)
    assert secret not in exc_info.value.metrics.error_message
    assert exc_info.value.metrics.usage_json is None


@pytest.mark.asyncio
async def test_async_invalid_json_raises_response_error(monkeypatch):
    _install_async(monkeypatch, [FakeResponse(200, _success_payload(content="not json at all"))])
    client = LlmClient(config=_make_config())

    with pytest.raises(LlmResponseError) as exc_info:
        await client.complete_json([{"role": "user", "content": "hi"}], stage="test")

    assert exc_info.value.content == "[redacted]"


@pytest.mark.asyncio
async def test_async_unconfigured_role_raises(monkeypatch):
    client = LlmClient(config=_make_config(api_url=""))
    with pytest.raises(LlmNotConfiguredError):
        await client.complete([{"role": "user", "content": "hi"}], stage="test")


@pytest.mark.asyncio
async def test_async_response_format_passed_through(monkeypatch):
    captured: list[dict] = []
    _install_async(monkeypatch, [FakeResponse(200, _success_payload())], captured=captured)
    client = LlmClient(config=_make_config())

    await client.complete_json(
        [{"role": "user", "content": "hi"}],
        stage="test",
        response_format={"type": "json_object"},
    )

    assert captured[0]["json"]["response_format"] == {"type": "json_object"}
    assert captured[0]["headers"]["Authorization"] == "Bearer test-key"


@pytest.mark.asyncio
async def test_async_json_parsing_tolerates_code_fence(monkeypatch):
    fenced = "```json\n{\"a\": 1}\n```"
    _install_async(monkeypatch, [FakeResponse(200, _success_payload(content=fenced))])
    client = LlmClient(config=_make_config())

    completion = await client.complete_json([{"role": "user", "content": "hi"}], stage="test")

    assert completion.data == {"a": 1}


# --- Sync client ---


def test_sync_complete_json_success(monkeypatch):
    _install_sync(monkeypatch, [FakeResponse(200, _success_payload())])
    client = SyncLlmClient(config=_make_config())

    completion = client.complete_json([{"role": "user", "content": "hi"}], stage="test")

    assert completion.data == {"ok": True}
    assert completion.metrics.total_tokens == 15


@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504])
def test_sync_transient_status_is_attempted_once(monkeypatch, status_code):
    calls = _install_sync(
        monkeypatch,
        [FakeResponse(status_code, {"error": {"message": "down"}})],
    )
    client = SyncLlmClient(config=_make_config(max_attempts=3))

    with pytest.raises(LlmCallError):
        client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1


def test_sync_default_403_is_not_retried(monkeypatch):
    calls = _install_sync(
        monkeypatch,
        [
            FakeResponse(403, {"error": {"message": "forbidden"}}),
            FakeResponse(200, _success_payload()),
        ],
    )
    client = SyncLlmClient(config=_make_config())

    with pytest.raises(LlmCallError) as exc_info:
        client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1
    assert exc_info.value.metrics.status_code == 403


def test_sync_auditor_403_is_not_retried(monkeypatch):
    calls = _install_sync(
        monkeypatch,
        [
            FakeResponse(403, {"error": {"message": "proxy refreshing"}}),
            FakeResponse(200, _success_payload()),
        ],
    )
    client = SyncLlmClient(config=_make_config(role=AUDITOR))

    with pytest.raises(LlmCallError) as exc_info:
        client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert calls["count"] == 1
    assert exc_info.value.metrics.status_code == 403


@pytest.mark.asyncio
async def test_sync_client_does_not_call_asyncio_run_in_running_loop(monkeypatch):
    _install_sync(monkeypatch, [FakeResponse(200, _success_payload())])
    client = SyncLlmClient(config=_make_config())

    completion = client.complete([{"role": "user", "content": "hi"}], stage="test")

    assert completion.content == '{"ok": true}'


def test_sync_unconfigured_role_raises():
    client = SyncLlmClient(config=_make_config(api_url=""))
    with pytest.raises(LlmNotConfiguredError):
        client.complete([{"role": "user", "content": "hi"}], stage="test")
