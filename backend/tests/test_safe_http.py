"""共享安全 HTTP 目标解析测试。"""

import pytest

from app.services.safe_http import SystemPublicResolver


class RecordingResolver:
    def __init__(self, addresses: tuple[str, ...]) -> None:
        self.addresses = addresses
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        self.calls.append((hostname, port))
        return self.addresses


@pytest.mark.asyncio
async def test_system_resolver_uses_trusted_fallback_for_clash_fake_ip(monkeypatch):
    fallback = RecordingResolver(("93.184.216.34",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("198.18.0.212",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("mineru.net", 443)

    assert addresses == ("93.184.216.34",)
    assert fallback.calls == [("mineru.net", 443)]


@pytest.mark.asyncio
async def test_system_resolver_uses_trusted_fallback_for_mixed_clash_fake_ips(monkeypatch):
    fallback = RecordingResolver(("93.184.216.34",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("198.18.0.99", "fdfe:dcba:9876::52")

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("api.siliconflow.cn", 443)

    assert addresses == ("93.184.216.34",)
    assert fallback.calls == [("api.siliconflow.cn", 443)]


@pytest.mark.asyncio
async def test_system_resolver_does_not_bypass_ordinary_private_dns(monkeypatch):
    fallback = RecordingResolver(("93.184.216.34",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("10.0.0.8",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("internal.example.com", 443)

    assert addresses == ("10.0.0.8",)
    assert fallback.calls == []


@pytest.mark.asyncio
async def test_system_resolver_does_not_bypass_ordinary_private_ipv6_dns(monkeypatch):
    fallback = RecordingResolver(("93.184.216.34",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("fd12:3456::8",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("internal.example.com", 443)

    assert addresses == ("fd12:3456::8",)
    assert fallback.calls == []
