"""连接探测必须保留安全错误类别，不暴露上游正文或凭据。"""

import ssl

import httpx
import pytest

from app.services.settings.model_providers import ModelProviderHttpGateway


class LocalResolver:
    """把任意域名固定解析到本机的假解析器。"""
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """返回本机回环地址。"""
        return ("127.0.0.1",)


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
async def test_chat_probe_preserves_http_status_without_upstream_body(status):
    """校验 chat 探针保留 HTTP 状态且不回显上游响应体。"""
    gateway = ModelProviderHttpGateway(
        resolver=LocalResolver(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(status, json={"error": "sk-secret-value"})
        ),
    )
    result = await gateway.probe_chat(
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-secret-value",
        model="test-model",
        prompt="Return JSON",
        api_style="responses",
    )
    assert result.status == "failed"
    assert result.failure_reason == f"http_{status}"
    assert "sk-secret-value" not in repr(result)


@pytest.mark.parametrize(
    ("error_kind", "expected"),
    [("timeout", "timeout"), ("connection", "connection_error"), ("tls", "tls_error")],
)
async def test_chat_probe_classifies_transport_failure(error_kind, expected):
    """校验 chat 探针把传输层异常归类为预期失败原因。"""
    def fail(request):
        if error_kind == "timeout":
            raise httpx.ReadTimeout("private upstream details", request=request)
        if error_kind == "tls":
            raise httpx.ConnectError("private upstream details", request=request) from ssl.SSLError("certificate failure")
        raise httpx.ConnectError("private upstream details", request=request)

    gateway = ModelProviderHttpGateway(
        resolver=LocalResolver(), transport=httpx.MockTransport(fail)
    )
    result = await gateway.probe_chat(
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-secret-value",
        model="test-model",
        prompt="Return JSON",
    )
    assert result.status == "failed"
    assert result.failure_reason == expected
    assert "private upstream details" not in repr(result)


async def test_chat_probe_sends_multimodal_image_and_thinking_level():
    """校验 chat 探针透传多模态图片消息与思考强度参数。"""
    import json

    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": "vision-model",
                "choices": [{"message": {"content": '{"ok":true}'}}],
            },
        )

    gateway = ModelProviderHttpGateway(
        resolver=LocalResolver(),
        transport=httpx.MockTransport(handler),
    )
    png_url = (
        "data:image/png;base64,"
        "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAJklEQVR42u3NMQ0AAAwDoPo33arYsQQMkB6LQCAQCAQCgUAg+BIMi1X0ptsIcT0AAAAASUVORK5CYII="
    )
    result = await gateway.probe_chat(
        api_url="http://127.0.0.1:3123/v1",
        api_key="sk-secret-value",
        model="vision-model",
        prompt="Return JSON",
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "Return JSON"},
                    {"type": "image_url", "image_url": {"url": png_url}},
                ],
            }
        ],
        default_thinking_level="low",
        thinking_level="minimal",
        supports_reasoning=True,
    )
    assert result.status == "success"
    assert captured["body"]["reasoning_effort"] == "minimal"
    content = captured["body"]["messages"][0]["content"]
    assert isinstance(content, list)
    assert content[1]["type"] == "image_url"
    assert content[1]["image_url"]["url"] == png_url


async def test_chat_probe_reports_incompatible_thinking_level_for_gemini_pro():
    """校验 Gemini 2.5 Pro 显式关闭思考时探针返回稳定失败原因。"""
    gateway = ModelProviderHttpGateway(
        resolver=LocalResolver(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"candidates": []})
        ),
    )
    result = await gateway.probe_chat(
        api_url="https://generativelanguage.googleapis.com/v1beta",
        api_key="sk-secret-value",
        model="gemini-2.5-pro",
        prompt="Return JSON",
        api_style="google_generative_ai",
        default_thinking_level="low",
        thinking_level="off",
        supports_reasoning=True,
    )
    assert result.status == "failed"
    assert result.failure_reason == "incompatible_thinking_level"


async def test_google_chat_path_deduplicates_models_prefix():
    """校验 Google 风格传入已带 models/ 前缀的模型名时不会重复拼接路径。"""
    captured_paths: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_paths.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": '{"ok":true}'}]}, "finishReason": "STOP"}
                ]
            },
        )

    gateway = ModelProviderHttpGateway(
        resolver=LocalResolver(),
        transport=httpx.MockTransport(handler),
    )
    result = await gateway.probe_chat(
        api_url="https://generativelanguage.googleapis.com/v1beta",
        api_key="sk-secret-value",
        model="models/gemini-2.5-flash",
        prompt="Return JSON",
        api_style="google_generative_ai",
    )
    assert result.status == "success"
    assert captured_paths == ["/v1beta/models/gemini-2.5-flash:generateContent"]