"""A4：真实出站路径、限额和兼容入口使用同一安全网关。"""

import asyncio
import gzip
import json
import time
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

import httpx
import pytest

from app.clients.provider_gateway import ProviderHttpStatusError, _parse_retry_after
from app.config import settings
from app.services.settings.call_telemetry import CallTelemetryContext
from app.services.settings.model_providers import ModelProviderHttpGateway
from app.utils.errors import BusinessError


class Resolver:
    def __init__(self, *addresses):
        self.addresses = tuple(addresses) or ("93.184.216.34",)

    async def resolve(self, hostname, port):
        return self.addresses


def local_target(**overrides):
    return {
        "target_id": "local-ollama", "scheme": "http", "hostname": "ollama",
        "port": 11434, "base_path": "/v1", "allowed_operations": ["models", "embedding"],
        "resolver": "compose", "allowed_addresses": ["172.28.1.0/24"], "auth_mode": "none",
        **overrides,
    }


async def embed(gateway, **overrides):
    return await gateway.embed(**{
        "api_url": "https://api.example.com/v1", "api_key": "test-key",
        "model": "test-model", "input_texts": ["test"], "dimensions": 1024,
        "encoding_format": "float", "timeout_seconds": 1.0,
        **overrides,
    })


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/../admin", "/%2e%2e/admin", "/%252e%252e/admin", "/chat/completions"])
async def test_direct_gateway_rejects_api_path_escape_before_http(path):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": []})

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(BusinessError):
        await embed(gateway, api_path=path)
    assert requests == []


@pytest.mark.asyncio
async def test_public_gateway_rejects_empty_credential_before_http():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(BusinessError):
        await embed(gateway, api_key="")
    assert requests == []


@pytest.mark.asyncio
async def test_gateway_blocks_http_redirect_without_forwarding_credentials():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(302, headers={"Location": "http://169.254.169.254/token"})

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="redirect_not_allowed"):
        await embed(gateway)
    assert len(requests) == 1


def test_retry_after_parser_accepts_delta_seconds_and_http_date_only():
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)

    assert _parse_retry_after("7", now=now) == 7.0
    assert _parse_retry_after(format_datetime(now + timedelta(seconds=12), usegmt=True), now=now) == 12.0
    assert _parse_retry_after("not-a-retry-delay", now=now) is None
    assert _parse_retry_after(" 7", now=now) is None


@pytest.mark.asyncio
async def test_http_status_error_only_exposes_safe_retry_after_metadata():
    def handler(request):
        return httpx.Response(
            429,
            headers={"Retry-After": "9", "X-Upstream-Secret": "header-canary"},
            content=b"body-canary",
        )

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(ProviderHttpStatusError) as raised:
        await embed(gateway, api_url="https://provider.example.invalid/private-canary")

    error = raised.value
    assert error.retry_after_seconds == 9.0
    assert error.response.status_code == 429
    assert str(error.request.url) == "https://model-provider.invalid/"
    assert dict(error.response.headers) == {}
    assert error.response.content == b""
    safe_text = repr(error) + str(error)
    assert "private-canary" not in safe_text
    assert "header-canary" not in safe_text
    assert "body-canary" not in safe_text


@pytest.mark.asyncio
async def test_chat_response_validator_marks_invalid_contract_without_exposing_response():
    def handler(request):
        return httpx.Response(200, json={
            "choices": [], "body_canary": "body-canary", "usage": {"total_tokens": 7},
        })

    telemetry = CallTelemetryContext(
        logical_call_id=uuid.uuid4(), purpose="llm_analyzer", model="test-model", operation="chat",
    )
    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    response = await gateway.request(
        "https://provider.example.invalid/private-canary",
        "chat",
        {"model": "test-model", "messages": []},
        "credential-canary",
        time.monotonic() + 1,
        telemetry=telemetry,
        response_validator=lambda payload: (
            isinstance(payload, dict)
            and isinstance(payload.get("choices"), list)
            and bool(payload["choices"])
        ),
    )

    assert response.payload == {"choices": [], "body_canary": "body-canary", "usage": {"total_tokens": 7}}
    assert telemetry.records[0].status == "upstream_invalid_response"
    assert telemetry.records[0].token_usage == 7
    safe_text = repr(telemetry.records[0]) + str(telemetry.records[0])
    assert "private-canary" not in safe_text
    assert "credential-canary" not in safe_text
    assert "body-canary" not in safe_text


@pytest.mark.asyncio
async def test_response_validator_exception_is_safely_recorded_as_invalid():
    def invalid_validator(payload):
        raise RuntimeError(f"unexpected validator body: {payload!r}")

    telemetry = CallTelemetryContext(
        logical_call_id=uuid.uuid4(), purpose="llm_analyzer", model="test-model", operation="chat",
    )
    gateway = ModelProviderHttpGateway(
        resolver=Resolver(), transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"choices": []})),
    )

    response = await gateway.request(
        "https://provider.example.invalid/v1",
        "chat",
        {"model": "test-model", "messages": []},
        "test-key",
        time.monotonic() + 1,
        telemetry=telemetry,
        response_validator=invalid_validator,
    )

    assert response.payload == {"choices": []}
    assert telemetry.records[0].status == "upstream_invalid_response"


class CompressedStream(httpx.AsyncByteStream):
    async def __aiter__(self):
        yield gzip.compress(json.dumps({"secret": "x" * 100_000}).encode())


@pytest.mark.asyncio
async def test_response_limit_counts_decompressed_stream_bytes():
    def handler(request):
        return httpx.Response(200, headers={"Content-Encoding": "gzip"}, stream=CompressedStream())

    gateway = ModelProviderHttpGateway(
        resolver=Resolver(), transport=httpx.MockTransport(handler), max_response_bytes=1024
    )
    with pytest.raises(ValueError, match="response_too_large"):
        await embed(gateway)


@pytest.mark.asyncio
async def test_request_size_limit_is_applied_before_http():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={})

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(ValueError, match="request_too_large"):
        await embed(gateway, input_texts=["x" * 65536])
    assert requests == []


@pytest.mark.asyncio
async def test_intranet_none_auth_never_sends_credentials_and_revocation_denies_next_call(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target()])
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": []})

    gateway = ModelProviderHttpGateway(
        resolver=Resolver(), intranet_resolver=Resolver("172.28.1.4"),
        transport=httpx.MockTransport(handler),
    )
    await embed(gateway, api_url="target://local-ollama", api_key="")
    assert str(requests[0].url) == "http://ollama:11434/v1/embeddings"
    assert "authorization" not in requests[0].headers

    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [])
    with pytest.raises(BusinessError):
        await embed(gateway, api_url="target://local-ollama", api_key="")
    assert len(requests) == 1


@pytest.mark.asyncio
async def test_operation_allowlist_and_stale_validated_target_cannot_bypass_revocation(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target()])
    gateway = ModelProviderHttpGateway(intranet_resolver=Resolver("172.28.1.4"))
    target = await gateway.resolve_target("target://local-ollama")
    with pytest.raises(BusinessError):
        await gateway.request(target, "chat", {}, "", time.monotonic() + 1)
    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [])
    with pytest.raises(BusinessError):
        await gateway.request(target, "models", None, "", time.monotonic() + 1)


@pytest.mark.asyncio
async def test_compose_recreate_uses_new_ip_and_closes_each_old_pool(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target()])
    resolver = Resolver("172.28.1.4")
    targets = []
    closed = []

    class RecordingTransport(httpx.MockTransport):
        async def aclose(self):
            closed.append(True)

    def transport_factory(target):
        targets.append(target)
        return RecordingTransport(lambda request: httpx.Response(200, json={"data": []}))

    gateway = ModelProviderHttpGateway(intranet_resolver=resolver, transport_factory=transport_factory)
    await embed(gateway, api_url="target://local-ollama", api_key="")
    resolver.addresses = ("172.28.1.8",)
    await embed(gateway, api_url="target://local-ollama", api_key="")
    assert [target.addresses for target in targets] == [("172.28.1.4",), ("172.28.1.8",)]
    assert closed == [True, True]


@pytest.mark.asyncio
async def test_dns_and_response_share_one_deadline():
    class SlowResolver:
        async def resolve(self, hostname, port):
            await asyncio.sleep(0.04)
            return ("93.184.216.34",)

    async def handler(request):
        await asyncio.sleep(0.04)
        return httpx.Response(200, json={})

    gateway = ModelProviderHttpGateway(resolver=SlowResolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(TimeoutError):
        await embed(gateway, timeout_seconds=0.06)


def test_gateway_deadline_uses_a_duration_with_uvloop_clock_epoch():
    """A time.monotonic deadline must not be passed to uvloop.timeout_at."""

    uvloop = pytest.importorskip("uvloop")

    async def scenario():
        gateway = ModelProviderHttpGateway(
            resolver=Resolver(),
            transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": []})),
        )
        response = await embed(gateway)
        assert response == {"data": []}

    with asyncio.Runner(loop_factory=uvloop.new_event_loop) as runner:
        runner.run(scenario())


def test_sync_models_and_async_embedding_share_operation_validation():
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"data": [{"id": "sample-model"}]})

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    response = gateway.request_sync(
        "https://api.example.com/v1", "models", None, "test-key", time.monotonic() + 1
    )
    assert response.payload == {"data": [{"id": "sample-model"}]}
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/v1/models"
    with pytest.raises(BusinessError):
        gateway.request_sync(
            "https://api.example.com:8443/v1", "models", None, "test-key", time.monotonic() + 1
        )
    assert len(requests) == 1


@pytest.fixture
def tls_contexts(tmp_path):
    import ssl
    from datetime import datetime, timedelta, timezone

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "provider.test")])
    now = datetime.now(timezone.utc)
    certificate = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("provider.test")]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / "test-ca.pem", tmp_path / "test-key.pem"
    cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
    ))
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert_path, key_path)
    client = ssl.create_default_context(cafile=str(cert_path))
    return server, client


@pytest.mark.asyncio
async def test_real_tls_keeps_hostname_sni_and_certificate_verification(monkeypatch, tls_contexts):
    from app.clients import provider_gateway

    server_context, client_context = tls_contexts
    seen_sni, requests = [], []
    server_context.set_servername_callback(lambda socket, name, context: seen_sni.append(name))

    async def handle(reader, writer):
        try:
            requests.append(await reader.readuntil(b"\r\n\r\n"))
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"data\":[]}")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=server_context)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target(
        hostname="provider.test", scheme="https", port=port, allowed_addresses=["127.0.0.1"],
        resolver="system", auth_mode="bearer",
    )])
    monkeypatch.setattr(provider_gateway.ssl, "create_default_context", lambda: client_context)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    try:
        async with server:
            gateway = ModelProviderHttpGateway(intranet_resolver=Resolver("127.0.0.1"))
            response = await gateway.request(
                "target://local-ollama", "models", None, "test-key", time.monotonic() + 2,
            )
        assert response.payload == {"data": []}
        assert seen_sni == ["provider.test"]
        assert f"Host: provider.test:{port}\r\n".encode() in requests[0]
        assert b"GET /v1/models HTTP/1.1\r\n" in requests[0]
        assert client_context.check_hostname is True
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
@pytest.mark.parametrize("wrong_hostname", [False, True])
async def test_tls_rejects_untrusted_ca_or_hostname_without_plaintext_retry(monkeypatch, tls_contexts, wrong_hostname):
    from app.clients import provider_gateway

    server_context, client_context = tls_contexts
    http_requests = []

    async def handle(reader, writer):
        http_requests.append(True)
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=server_context)
    port = server.sockets[0].getsockname()[1]
    monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target(
        hostname="wrong.test" if wrong_hostname else "provider.test", scheme="https", port=port,
        allowed_addresses=["127.0.0.1"], resolver="system", auth_mode="bearer",
    )])
    if wrong_hostname:
        monkeypatch.setattr(provider_gateway.ssl, "create_default_context", lambda: client_context)
    try:
        async with server:
            gateway = ModelProviderHttpGateway(intranet_resolver=Resolver("127.0.0.1"))
            result = await gateway.probe(api_url="target://local-ollama", api_key="test-key")
        assert result.status == "failed"
        assert result.failure_reason == "tls_error"
        assert http_requests == []
    finally:
        server.close()
        await server.wait_closed()


@pytest.mark.asyncio
async def test_connection_maximum_age_also_bounds_slow_in_use_connections(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_PROVIDER_CONNECTION_MAX_AGE_SECONDS", 0.01)

    async def handler(request):
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={})

    gateway = ModelProviderHttpGateway(resolver=Resolver(), transport=httpx.MockTransport(handler))
    with pytest.raises(TimeoutError):
        await embed(gateway)


@pytest.mark.asyncio
async def test_allowlist_tightening_during_dns_denies_dispatch(monkeypatch):
    monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target()])
    requests = []

    class ChangingResolver:
        async def resolve(self, hostname, port):
            monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [local_target(
                allowed_addresses=["172.28.2.0/24"],
            )])
            return ("172.28.1.4",)

    gateway = ModelProviderHttpGateway(
        intranet_resolver=ChangingResolver(),
        transport=httpx.MockTransport(lambda request: requests.append(request) or httpx.Response(200, json={})),
    )
    with pytest.raises(BusinessError):
        await embed(gateway, api_url="target://local-ollama", api_key="")
    assert requests == []
