"""模块职责：后端自动化测试（backend/tests/test_security.py）。"""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import socket
import time
import uuid

import httpx
import jwt
import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from app.config import Settings, settings
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import (
    create_jwt_token,
    decode_jwt_token,
    validate_file,
    validate_file_metadata,
)


class FakeProviderResolver:
    """解析器替身：返回预置地址并记录每次解析的主机与端口。"""
    def __init__(self, addresses: list[str]):
        self.addresses = addresses
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """记录解析请求并返回预置地址列表。"""
        self.calls.append((hostname, port))
        return tuple(self.addresses)


def test_validate_file_accepts_docx():
    """验证 docx 文件按扩展名与内容被接受。"""
    assert validate_file(b"PK\x03\x04fake docx bytes", "worksheet.docx") == ".docx"


def test_validate_file_accepts_pdf():
    """验证 PDF 文件按扩展名与内容被接受。"""
    assert validate_file(b"%PDF fake pdf bytes", "worksheet.pdf") == ".pdf"


def test_validate_file_metadata_accepts_streamed_header():
    """验证仅凭流式头部字节即可完成文件元数据校验。"""
    assert validate_file_metadata(19, "worksheet.pdf", b"%PDF fake pdf bytes") == ".pdf"


def test_validate_file_metadata_rejects_mismatched_header():
    """验证头部与扩展名不符时报 MIME 不匹配。"""
    with pytest.raises(BusinessError) as exc_info:
        validate_file_metadata(18, "worksheet.pdf", b"\x89PNG fake bytes")

    assert exc_info.value.code == ErrorCode.MIME_MISMATCH


def test_model_secret_encryption_key_may_be_empty_in_development():
    """验证开发环境允许模型密钥加密密钥为空。"""
    configured = Settings(
        _env_file=None,
        ENV="development",
        MODEL_SECRET_ENCRYPTION_KEY="",
    )

    assert configured.MODEL_SECRET_ENCRYPTION_KEY == ""


def test_production_rejects_empty_model_secret_encryption_key():
    """验证生产环境拒绝空的模型密钥加密密钥。"""
    with pytest.raises(ValidationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        Settings(
            _env_file=None,
            ENV="production",
            JWT_SECRET="production-jwt-secret-at-least-64-bytes-long-1234567890",
            MODEL_SECRET_ENCRYPTION_KEY="",
        )


def test_production_rejects_invalid_model_secret_encryption_key_format():
    """验证生产环境拒绝格式非法的模型密钥加密密钥。"""
    with pytest.raises(ValidationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        Settings(
            _env_file=None,
            ENV="production",
            JWT_SECRET="production-jwt-secret-at-least-64-bytes-long-1234567890",
            MODEL_SECRET_ENCRYPTION_KEY="not-a-fernet-key",
        )


def test_settings_declares_previous_model_secret_encryption_keys():
    """验证配置声明了历史加密密钥字段。"""
    assert "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS" in Settings.model_fields


def test_settings_rejects_invalid_previous_model_secret_encryption_key():
    """验证历史加密密钥列表中的非法取值被拒绝。"""
    with pytest.raises(ValidationError, match="MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS"):
        Settings(
            _env_file=None,
            ENV="development",
            MODEL_SECRET_ENCRYPTION_KEY=Fernet.generate_key().decode(),
            MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS=["not-a-fernet-key"],
        )


def test_model_secret_encrypts_roundtrip_and_masks_only_last_four():
    """验证密钥加密可往返，掩码只保留末四位。"""
    from app.services.secrets import decrypt_secret, encrypt_secret, mask_secret

    encryption_key = Fernet.generate_key().decode()
    ciphertext = encrypt_secret("sk-live-sensitive-1234", encryption_key=encryption_key)

    assert ciphertext != b"sk-live-sensitive-1234"
    assert decrypt_secret(ciphertext, encryption_key=encryption_key) == "sk-live-sensitive-1234"
    assert mask_secret("sk-live-sensitive-1234") == "****1234"


def test_model_secret_operations_reject_missing_or_invalid_keys():
    """验证缺失或非法的加密密钥在加密时报配置错误。"""
    from app.services.secrets import ModelSecretConfigurationError, encrypt_secret

    with pytest.raises(ModelSecretConfigurationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        encrypt_secret("sk-live-sensitive-1234", encryption_key="")
    with pytest.raises(ModelSecretConfigurationError, match="MODEL_SECRET_ENCRYPTION_KEY"):
        encrypt_secret("sk-live-sensitive-1234", encryption_key="not-a-fernet-key")


def test_model_secret_decryption_rejects_a_different_key_without_leaking_plaintext():
    """验证换钥后解密失败，且错误信息不泄露明文。"""
    from app.services.secrets import (
        ModelSecretDecryptionError,
        decrypt_secret,
        encrypt_secret,
    )

    ciphertext = encrypt_secret(
        "sk-live-sensitive-1234",
        encryption_key=Fernet.generate_key().decode(),
    )

    with pytest.raises(ModelSecretDecryptionError) as exc_info:
        decrypt_secret(ciphertext, encryption_key=Fernet.generate_key().decode())

    assert "sk-live-sensitive-1234" not in str(exc_info.value)


def test_model_secret_decrypts_with_previous_key_and_marks_rotation_needed():
    """验证历史密钥可解密，并标记需要轮换。"""
    from app.services.secrets import decrypt_secret_with_rotation, encrypt_secret

    current_key = Fernet.generate_key().decode()
    previous_key = Fernet.generate_key().decode()
    ciphertext = encrypt_secret(
        "sk-live-sensitive-1234",
        encryption_key=previous_key,
    )

    decrypted = decrypt_secret_with_rotation(
        ciphertext,
        encryption_key=current_key,
        previous_encryption_keys=[previous_key],
    )

    assert decrypted.plaintext == "sk-live-sensitive-1234"
    assert decrypted.needs_rotation is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_url",
    [
        "ftp://api.example.com/v1",
        "https://user:password@api.example.com/v1",
    ],
)
async def test_provider_target_rejects_unsupported_scheme_or_userinfo(api_url):
    """验证非 http(s) 协议或含凭据的提供方地址被拒绝。"""
    from app.services.settings.model_providers import validate_provider_target

    with pytest.raises(BusinessError) as exc_info:
        await validate_provider_target(
            api_url,
            resolver=FakeProviderResolver(["93.184.216.34"]),
        )

    assert exc_info.value.code == ErrorCode.VALIDATION_ERROR


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_url",
    [
        "http://api.example.com/v1",
        "https://localhost/v1",
        "https://127.0.0.1/v1",
        "https://10.0.0.1/v1",
        "https://169.254.169.254/v1",
        "https://224.0.0.1/v1",
        "https://[::1]/v1",
    ],
)
async def test_provider_target_allows_local_and_private_destinations(api_url):
    """验证回环、局域网与公网目标都被接受，且仍解析并固定到本次得到的地址。

    来源：model_providers.validate_provider_target —— 模型服务是管理员直接配置的可信
    目标，与 PI-Desktop 的本地优先语义一致，不再按地址段拒绝；防护落在「解析一次并固定
    IP」上（见 test_pinned_network_backend_connects_to_validated_ip_not_hostname）。
    """
    from app.services.settings.model_providers import validate_provider_target

    target = await validate_provider_target(
        api_url,
        resolver=FakeProviderResolver(["93.184.216.34"]),
    )

    assert target.hostname
    assert target.addresses


@pytest.mark.asyncio
async def test_provider_target_keeps_mixed_public_and_private_dns_answers():
    """验证解析结果混有私网地址时不再整体拒绝，而是把全部地址固定返回。"""
    from app.services.settings.model_providers import validate_provider_target

    resolver = FakeProviderResolver(["93.184.216.34", "10.0.0.8"])

    target = await validate_provider_target(
        "https://api.example.com/v1",
        resolver=resolver,
    )

    assert target.addresses == ("93.184.216.34", "10.0.0.8")
    assert resolver.calls == [("api.example.com", 443)]


@pytest.mark.asyncio
async def test_provider_target_returns_all_validated_public_addresses():
    """验证校验通过时返回主机、端口与全部公网地址。"""
    from app.services.settings.model_providers import validate_provider_target

    resolver = FakeProviderResolver(["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"])

    target = await validate_provider_target(
        "https://api.example.com/v1",
        resolver=resolver,
    )

    assert target.hostname == "api.example.com"
    assert target.port == 443
    assert target.addresses == (
        "93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    )


def _patch_system_dns(monkeypatch, addresses: list[str]) -> list[tuple[str, int]]:
    """把当前事件循环的 getaddrinfo 替换为固定地址，并记录解析调用。"""
    loop = asyncio.get_running_loop()
    calls: list[tuple[str, int]] = []

    async def fake_getaddrinfo(hostname: str, port: int, *args, **kwargs):
        calls.append((hostname, port))
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in addresses
        ]

    monkeypatch.setattr(loop, "getaddrinfo", fake_getaddrinfo)
    return calls


@pytest.mark.asyncio
async def test_provider_resolver_keeps_clash_fake_ip_from_system_dns(monkeypatch):
    """模型服务沿用系统 DNS：Clash 假 IP 原样返回，不回退公网 DoH 破坏代理映射。"""
    from app.services import safe_http
    from app.services.settings.model_providers import SystemProviderResolver

    calls = _patch_system_dns(monkeypatch, ["198.18.0.99"])

    async def unexpected_doh(*args, **kwargs):
        raise AssertionError("model provider resolver must not fall back to public DoH")

    monkeypatch.setattr(safe_http.CloudflareDohPublicResolver, "resolve", unexpected_doh)
    resolver = SystemProviderResolver()

    addresses = await resolver.resolve("api.siliconflow.cn", 443)

    assert addresses == ("198.18.0.99",)
    assert calls == [("api.siliconflow.cn", 443)]


@pytest.mark.asyncio
async def test_provider_resolver_keeps_private_system_dns_addresses(monkeypatch):
    """系统 DNS 返回的内网地址同样保留，管理员可指向内网模型服务。"""
    from app.services.settings.model_providers import SystemProviderResolver

    calls = _patch_system_dns(monkeypatch, ["10.0.0.8"])
    resolver = SystemProviderResolver()

    addresses = await resolver.resolve("internal.example.com", 443)

    assert addresses == ("10.0.0.8",)
    assert calls == [("internal.example.com", 443)]


@pytest.mark.asyncio
async def test_cloudflare_doh_resolver_returns_only_address_answers():
    """验证 DoH 解析只取 A 与 AAAA 记录，忽略其他类型。"""
    from app.services.settings.model_providers import CloudflareDohProviderResolver

    requested_types: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_types.append(request.url.params["type"])
        if request.url.params["type"] == "A":
            return httpx.Response(
                200,
                json={
                    "Status": 0,
                    "Answer": [
                        {"name": "api.example.com", "type": 1, "data": "93.184.216.34"},
                        {"name": "api.example.com", "type": 5, "data": "ignored.example.com"},
                    ],
                },
            )
        return httpx.Response(
            200,
            json={
                "Status": 0,
                "Answer": [
                    {
                        "name": "api.example.com",
                        "type": 28,
                        "data": "2606:2800:220:1:248:1893:25c8:1946",
                    }
                ],
            },
        )

    resolver = CloudflareDohProviderResolver(transport=httpx.MockTransport(handler))

    addresses = await resolver.resolve("api.example.com", 443)

    assert addresses == (
        "93.184.216.34",
        "2606:2800:220:1:248:1893:25c8:1946",
    )
    assert requested_types == ["A", "AAAA"]


@pytest.mark.asyncio
async def test_pinned_network_backend_connects_to_validated_ip_not_hostname():
    """验证固定网络后端连接校验过的 IP 而不是主机名。"""
    from app.services.settings.model_providers import PinnedNetworkBackend

    class RecordingBackend:
        def __init__(self):
            self.hosts: list[str] = []

        async def connect_tcp(self, host, port, **kwargs):
            self.hosts.append(host)
            return object()

        async def connect_unix_socket(self, path, **kwargs):
            raise AssertionError("unix sockets are not allowed")

        async def sleep(self, seconds):
            await asyncio.sleep(seconds)

    delegate = RecordingBackend()
    backend = PinnedNetworkBackend(
        hostname="api.example.com",
        addresses=("93.184.216.34",),
        delegate=delegate,
    )

    await backend.connect_tcp("api.example.com", 443)

    assert delegate.hosts == ["93.184.216.34"]


def _provider_gateway(handler, *, total_timeout=1.0, max_response_bytes=1024 * 1024):
    from app.services.settings.model_providers import ModelProviderHttpGateway

    return ModelProviderHttpGateway(
        resolver=FakeProviderResolver(["93.184.216.34"]),
        transport=httpx.MockTransport(handler),
        total_timeout=total_timeout,
        max_response_bytes=max_response_bytes,
    )


async def _probe_embedding(gateway):
    """按生产入口调用向量探测：网关不再提供无用途的通用 probe。"""
    return await gateway.probe_embedding(
        api_url="https://api.example.com/v1",
        api_key="sk-sensitive-1234",
        model="test-embedding-model",
        input_text="1+1=?",
        dimensions=1024,
        encoding_format="float",
    )


@pytest.mark.asyncio
async def test_provider_gateway_rejects_redirect_without_following_location():
    """验证提供方网关拒绝跳转且不跟随新地址，也不泄露密钥。"""
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(302, headers={"Location": "https://127.0.0.1/private"})

    result = await _probe_embedding(_provider_gateway(handler))

    assert result.status == "failed"
    assert requested_urls == ["https://api.example.com/v1/embeddings"]
    assert "sk-sensitive-1234" not in repr(result)


@pytest.mark.asyncio
async def test_provider_gateway_rejects_response_larger_than_limit():
    """验证响应超过上限时失败并记录原因。"""
    payload = json.dumps(
        {
            "data": [{"embedding": [0.25] * 1024}],
            "padding": "x" * 4096,
        }
    ).encode()

    result = await _probe_embedding(
        _provider_gateway(
            lambda request: httpx.Response(200, content=payload),
            max_response_bytes=1024,
        )
    )

    assert result.status == "failed"
    assert result.failure_reason == "response_too_large"


@pytest.mark.asyncio
async def test_provider_gateway_applies_total_request_deadline():
    """验证网关按总超时中断慢响应并记录超时原因。"""
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(
            200,
            json={"data": [{"embedding": [0.25] * 1024}]},
        )

    started_at = time.perf_counter()
    result = await _probe_embedding(_provider_gateway(handler, total_timeout=0.01))

    assert result.status == "failed"
    assert result.failure_reason == "timeout"
    assert time.perf_counter() - started_at < 0.05


def test_zjw_access_restricted_stage_error_is_stable_and_secret_free():
    """详情受限错误只暴露稳定 code/文案，不携带外站异常或敏感查询。"""

    from app.services.imports.stages.prepare_pdf import ImportStageError

    error = ImportStageError(
        "ZJW_ACCESS_RESTRICTED",
        "组卷网详情访问受限",
        retryable=False,
    )
    payload = {
        "code": error.code,
        "message": error.safe_message,
        "retryable": error.retryable,
        "exception": str(error),
    }
    serialized = json.dumps(payload, ensure_ascii=False)
    assert payload == {
        "code": "ZJW_ACCESS_RESTRICTED",
        "message": "组卷网详情访问受限",
        "retryable": False,
        "exception": "组卷网详情访问受限",
    }
    assert "token=" not in serialized
    assert "Cookie" not in serialized
    assert "Authorization" not in serialized
    assert "secret" not in serialized.lower()


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
TEST_JWT_SECRET = "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234"


@pytest.fixture
def _jwt_secret(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)


@pytest.mark.usefixtures("_jwt_secret")
@pytest.mark.parametrize("role", ["admin", "user"])
def test_create_token_contains_only_shared_identity_and_exp(role):
    """校验签发的 token 只含 user_id、role 与 exp，不含租户信息。"""
    token = create_jwt_token(str(USER_ID), role)

    payload = decode_jwt_token(token)

    assert payload["user_id"] == str(USER_ID)
    assert payload["role"] == role
    assert "exp" in payload
    assert "tenant_id" not in payload
    assert set(payload) == {"user_id", "role", "exp"}


@pytest.mark.usefixtures("_jwt_secret")
@pytest.mark.parametrize(
    "claims",
    [
        {"user_id": str(USER_ID), "role": "user"},
        {"user_id": str(USER_ID), "role": "user", "exp": "not-a-timestamp"},
        {"user_id": str(USER_ID), "role": "user", "exp": None},
    ],
)
def test_decode_requires_valid_exp_claim(claims):
    """校验缺少合法 exp 声明的 token 被拒绝。"""
    token = jwt.encode(claims, TEST_JWT_SECRET, algorithm=settings.JWT_ALGORITHM)

    with pytest.raises(BusinessError) as exc_info:
        decode_jwt_token(token)

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.usefixtures("_jwt_secret")
@pytest.mark.parametrize(
    "token",
    [
        jwt.encode(
            {
                "user_id": str(USER_ID),
                "role": "admin",
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            key="",
            algorithm="none",
        ),
        jwt.encode(
            {
                "user_id": str(USER_ID),
                "role": "admin",
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            key=TEST_JWT_SECRET,
            algorithm="HS384",
        ),
    ],
)
def test_decode_rejects_none_and_algorithm_downgrade(token):
    """校验拒绝 none 算法与算法降级攻击。"""
    with pytest.raises(BusinessError) as exc_info:
        decode_jwt_token(token)

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN
