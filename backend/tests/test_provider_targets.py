"""A4：目标准入不能被直调 API、DNS 混合答案或部署配置绕过。"""

import pytest
from pydantic import ValidationError

from app.config import Settings, settings
from app.schemas.settings import ModelProviderCreate, QuestionEmbeddingParameters
from app.services.settings.model_providers import validate_provider_target
from app.utils.errors import BusinessError


class StaticResolver:
    def __init__(self, *addresses):
        self.addresses = tuple(addresses)
        self.calls = []

    async def resolve(self, hostname, port):
        self.calls.append((hostname, port))
        return self.addresses


def intranet_target(**overrides):
    return {
        "target_id": "local-ollama",
        "scheme": "http",
        "hostname": "ollama",
        "port": 11434,
        "base_path": "/v1",
        "allowed_operations": ["models", "embedding", "chat"],
        "resolver": "compose",
        "allowed_addresses": ["172.28.1.0/24"],
        "auth_mode": "none",
        **overrides,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    [
        "http://api.example.com/v1",
        "https://api.example.com:8443/v1",
        "https://api.example.com:0/v1",
        "https://api.example.com/v1?secret=canary",
        "https://api.example.com/v1#fragment",
        "https://api.example.com/v1?",
        "https://@api.example.com/v1",
        "https://api.example.com/v1/../admin",
        "https://api.example.com/v1/%2e%2e/admin",
        "https://api.example.com/v1/%252e%252e/admin",
        "https://api.example.com/v1\\admin",
        "https://api.example.com/v1\n/admin",
    ],
)
async def test_public_target_rejects_nonstandard_origin_and_path(url):
    with pytest.raises(BusinessError):
        await validate_provider_target(url, resolver=StaticResolver("93.184.216.34"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.0.0.1", "169.254.169.254", "100.64.0.1",
        "::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
        "2002:7f00:1::", "64:ff9b::7f00:1", "64:ff9b:1::1",
    ],
)
async def test_gateway_blocks_private_ips_in_any_dns_answer(address):
    with pytest.raises(BusinessError):
        await validate_provider_target(
            "https://api.example.com/v1",
            resolver=StaticResolver("93.184.216.34", address),
        )


@pytest.mark.asyncio
async def test_public_target_normalizes_mapped_public_ipv6():
    target = await validate_provider_target(
        "https://api.example.com/v1",
        resolver=StaticResolver("::ffff:93.184.216.34", "93.184.216.34"),
    )
    assert target.addresses == ("93.184.216.34",)
    assert target.hostname == "api.example.com"
    assert target.port == 443


@pytest.mark.parametrize(
    "path",
    [
        "https://attacker.example/embeddings", "//attacker.example/embeddings",
        "/../embeddings", "/%2e%2e/embeddings", "/%252e%252e/embeddings",
        "/v1%2f..%2fembeddings", "/embeddings?key=canary", "/embeddings#x",
        "/embeddings\\..\\admin", "/admin", "/chat/completions",
    ],
)
def test_embedding_path_only_accepts_adapter_operation(path):
    with pytest.raises(ValidationError):
        QuestionEmbeddingParameters(api_path=path)


def test_valid_deployment_configuration_does_not_resolve_or_probe():
    config = Settings(_env_file=None, MATH_AGENT_INTRANET_ALLOWLIST=[intranet_target()])
    assert config.MATH_AGENT_INTRANET_ALLOWLIST[0]["target_id"] == "local-ollama"


@pytest.mark.parametrize(
    "overrides",
    [
        {"hostname": "*.internal"},
        {"hostname": "ollama/path"},
        {"port": 0},
        {"base_path": "/v1/../admin"},
        {"allowed_operations": ["download"]},
        {"allowed_operations": []},
        {"allowed_addresses": []},
        {"allowed_addresses": ["0.0.0.0/0"]},
        {"allowed_addresses": ["::/0"]},
        {"allowed_addresses": ["169.254.169.254"]},
        {"allowed_addresses": ["127.0.0.0/8"]},
        {"allowed_addresses": ["93.184.216.34"], "auth_mode": "none"},
        {"resolver": "public-doh"},
        {"api_key": "deployment-secret-must-not-be-accepted"},
    ],
)
def test_deployment_configuration_rejects_broad_or_ambiguous_targets(overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, MATH_AGENT_INTRANET_ALLOWLIST=[intranet_target(**overrides)])


def test_duplicate_target_id_or_shared_origin_or_hostname_is_rejected():
    for second in (
        intranet_target(),
        intranet_target(target_id="other-service"),
        intranet_target(target_id="other-service", port=11435),
    ):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, MATH_AGENT_INTRANET_ALLOWLIST=[intranet_target(), second])


def test_create_accepts_only_target_id_for_intranet(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [intranet_target()])
    body = ModelProviderCreate(name="Local", provider_type="ollama", target_id="local-ollama")
    assert body.target_id == "local-ollama"
    assert body.api_url is None
    assert body.api_key == ""

    for extra in (
        {"api_url": "http://ollama:11434/v1"},
        {"api_url": "https://public.example/v1"},
        {"port": 1234},
        {"hostname": "other-service"},
        {"auth_mode": "none"},
    ):
        with pytest.raises(ValidationError):
            ModelProviderCreate(
                name="Local", provider_type="ollama", target_id="local-ollama", **extra
            )


@pytest.mark.parametrize("key", ["", "  "])
def test_public_create_never_inherits_an_empty_key(key):
    with pytest.raises(ValidationError):
        ModelProviderCreate(
            name="Public", provider_type="openai", api_url="https://api.example.com/v1",
            api_key=key,
        )


@pytest.mark.asyncio
async def test_compose_target_uses_intranet_resolver_and_all_address_constraints(monkeypatch):
    from app.clients.provider_targets import resolve_target

    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [intranet_target()])
    public = StaticResolver("93.184.216.34")
    internal = StaticResolver("172.28.1.4", "172.28.1.5")
    target = await resolve_target(
        target_id="local-ollama", resolver=public, intranet_resolver=internal
    )
    assert target.api_url == "http://ollama:11434/v1"
    assert target.addresses == ("172.28.1.4", "172.28.1.5")
    assert target.auth_mode == "none"
    assert public.calls == []
    assert internal.calls == [("ollama", 11434)]

    internal.addresses = ("172.28.1.4", "172.29.1.1")
    with pytest.raises(BusinessError):
        await resolve_target(target_id="local-ollama", intranet_resolver=internal)


@pytest.mark.asyncio
async def test_loopback_requires_explicit_target_and_exact_address(monkeypatch):
    from app.clients.provider_targets import resolve_target

    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [intranet_target(
        hostname="127.0.0.1", allowed_addresses=["127.0.0.1"], resolver="system"
    )])
    target = await resolve_target(target_id="local-ollama")
    assert target.addresses == ("127.0.0.1",)
    with pytest.raises(BusinessError):
        await resolve_target(public_url="http://127.0.0.1:11434/v1")
    with pytest.raises(BusinessError):
        await resolve_target(target_id="unregistered")


def test_presets_cli_lists_configuration_without_database_or_network(monkeypatch, capsys):
    import json
    from app import cli

    monkeypatch.setitem(settings.__dict__, "MATH_AGENT_INTRANET_ALLOWLIST", [intranet_target()])

    def forbidden():
        raise AssertionError("presets must not acquire a database or gateway")

    monkeypatch.setattr(cli, "AsyncSessionLocal", forbidden)
    monkeypatch.setattr(cli, "get_model_http_gateway", forbidden)
    assert cli.main(["model-provider-presets"]) == 0
    output = capsys.readouterr().out
    assert any(item["target_id"] == "local-ollama" for item in json.loads(output))
    assert "172.28.1" not in output
    assert "api_key" not in output


def test_cloud_metadata_ipv6_cannot_be_allowlisted():
    with pytest.raises(ValidationError):
        Settings(_env_file=None, MATH_AGENT_INTRANET_ALLOWLIST=[intranet_target(
            hostname="fd00:ec2::254", allowed_addresses=["fd00:ec2::254"], resolver="system",
        )])


def test_invalid_deployment_configuration_does_not_echo_unrelated_secrets():
    with pytest.raises(ValidationError) as caught:
        Settings(
            _env_file=None, SILICONFLOW_API_KEY="configuration-error-secret-canary",
            MATH_AGENT_INTRANET_ALLOWLIST=[intranet_target(allowed_addresses=["0.0.0.0/0"])],
        )
    assert "configuration-error-secret-canary" not in str(caught.value)


@pytest.mark.asyncio
async def test_exact_mapped_ipv6_allowlist_is_compared_in_normalized_address_space(monkeypatch):
    from app.clients.provider_targets import resolve_target

    monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [intranet_target(
        allowed_addresses=["::ffff:172.28.1.4/128"],
    )])
    target = await resolve_target(target_id="local-ollama", intranet_resolver=StaticResolver("::ffff:172.28.1.4"))
    assert target.addresses == ("172.28.1.4",)
