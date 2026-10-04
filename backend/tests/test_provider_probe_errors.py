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
