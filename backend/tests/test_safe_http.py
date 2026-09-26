"""共享安全 HTTP 目标解析测试。"""

import pytest

from app.services.safe_http import SystemPublicResolver, resolve_public_https_target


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


@pytest.mark.asyncio
async def test_system_resolver_uses_trusted_fallback_for_clash_verge_ipv6_fake_ip(
    monkeypatch,
):
    """Clash Verge 的 IPv6 假 IP 网段是 2001:2::/64，也必须触发 DoH 回退。

    实测：本机 Clash Verge 配置 fake-ip-range6 为 2001:2::0/64，mineru.net 因此被
    解析成 198.18.0.116 + 2001:2::75 的混合结果；只认 198.18.0.0/15 时 v6 假 IP 逃过
    判定，整个结果被判成「不是假 IP」，既不回退 DoH，又会在公网校验处被拒绝，
    真实导入任务直接以 MINERU_URL_UNSAFE 失败。
    """

    fallback = RecordingResolver(("8.222.88.164",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("198.18.0.116", "2001:2::75")

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("clash-verge-v6.example.com", 443)

    assert addresses == ("8.222.88.164",)
    assert fallback.calls == [("clash-verge-v6.example.com", 443)]


@pytest.mark.asyncio
async def test_system_resolver_uses_trusted_fallback_for_ipv6_only_clash_verge_fake_ip(
    monkeypatch,
):
    """只返回一个 2001:2::/64 地址时同样按假 IP 处理。"""

    fallback = RecordingResolver(("8.222.87.59",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("2001:2::75",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("clash-verge-v6-only.example.com", 443)

    assert addresses == ("8.222.87.59",)
    assert fallback.calls == [("clash-verge-v6-only.example.com", 443)]


@pytest.mark.asyncio
async def test_system_resolver_does_not_treat_public_ipv6_as_clash_fake_ip(monkeypatch):
    """真实公网 IPv6 不得被误判成假 IP，也不得触发 DoH 回退。"""

    fallback = RecordingResolver(("93.184.216.34",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("2400:3200::1",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    addresses = await resolver.resolve("public-v6.example.com", 443)

    assert addresses == ("2400:3200::1",)
    assert fallback.calls == []


@pytest.mark.asyncio
async def test_mixed_fake_and_public_system_answer_is_not_rescued_by_fallback(monkeypatch):
    """假 IP 与真实公网 IP 混合时不得回退 DoH，整组结果须经公网校验并被拒绝。

    防回归：若把「全部是假 IP」误改为「任一是假 IP」，这里会回退 DoH 而通过校验。
    """

    fallback = RecordingResolver(("93.184.216.34",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("198.18.0.9", "2400:3200::1")

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    with pytest.raises(ValueError, match="public_addresses"):
        await resolve_public_https_target("https://mixed-fake.example.com/x", resolver=resolver)
    assert fallback.calls == []


@pytest.mark.asyncio
async def test_private_address_from_doh_fallback_is_still_rejected(monkeypatch):
    """回退 DoH 后返回的私网地址仍须被公网校验拒绝，回退不是 SSRF 豁免。"""

    fallback = RecordingResolver(("10.0.0.8",))
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        return ("2001:2::75",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    with pytest.raises(ValueError, match="public_addresses"):
        await resolve_public_https_target("https://doh-private.example.com/x", resolver=resolver)
    assert fallback.calls == [("doh-private.example.com", 443)]
