"""共享安全 HTTP 目标解析测试。"""

import asyncio
from unittest import mock

import httpcore
import httpx
import pytest

from app.services import safe_http
from app.services.safe_http import (
    CloudflareDohPublicResolver,
    PinnedAsyncHTTPTransport,
    ResolvedHttpsTarget,
    SystemPublicResolver,
    resolve_public_https_target,
)


class RecordingResolver:
    """记录解析调用并返回预置地址的假解析器。"""
    def __init__(self, addresses: tuple[str, ...]) -> None:
        self.addresses = addresses
        self.calls: list[tuple[str, int]] = []

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """记录解析请求并返回预置地址。"""
        self.calls.append((hostname, port))
        return self.addresses


@pytest.mark.asyncio
async def test_system_resolver_uses_trusted_fallback_for_clash_fake_ip(monkeypatch):
    """校验 Clash 伪 IP 会改用可信回退解析。"""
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
    """校验混合伪 IP（IPv4+IPv6）同样触发可信回退。"""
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
    """校验普通私网 DNS 结果不会被回退替换。"""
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
    """校验普通私网 IPv6 DNS 结果不会被回退替换。"""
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

_PINNED_TARGET = ResolvedHttpsTarget(
    url="https://mineru.net/api/v4/file-urls/batch",
    hostname="mineru.net",
    port=443,
    addresses=("8.222.88.164",),
)


def _pinned_transport() -> PinnedAsyncHTTPTransport:
    return PinnedAsyncHTTPTransport(_PINNED_TARGET)


@pytest.mark.asyncio
async def test_pinned_transport_maps_httpcore_read_timeout_to_httpx():
    """建连/取响应头阶段的 httpcore 读超时必须映射成 httpx 超时。

    调用方（mineru_client、组卷网 collector）用
    ``except (httpx.TimeoutException, httpx.NetworkError)`` 判定可重试与降级，
    未映射的 httpcore 异常会整条绕过该判定。
    """

    with mock.patch.object(
        httpcore.AsyncConnectionPool,
        "handle_async_request",
        mock.AsyncMock(side_effect=httpcore.ReadTimeout("read timeout")),
    ):
        async with httpx.AsyncClient(transport=_pinned_transport()) as client:
            with pytest.raises(httpx.ReadTimeout) as raised:
                await client.get(_PINNED_TARGET.url)

    assert isinstance(raised.value, (httpx.TimeoutException, httpx.NetworkError))


class _TimingOutBodyStream:
    """模拟真实 httpcore 连接流：先给首块，再在读超时时中断。"""

    async def __aiter__(self):
        yield b'{"code": 0}'
        raise httpcore.ReadTimeout("read timeout")

    async def aclose(self) -> None:
        """关闭超时响应流并返回 None。"""
        return None


@pytest.mark.asyncio
async def test_pinned_transport_maps_httpcore_read_timeout_while_streaming_body():
    """读取响应体阶段的 httpcore 读超时同样必须映射成 httpx 超时。"""

    async def handle_async_request(pool, request):
        return httpcore.Response(
            200,
            headers=[(b"content-type", b"application/json")],
            content=_TimingOutBodyStream(),
        )

    with mock.patch.object(
        httpcore.AsyncConnectionPool,
        "handle_async_request",
        handle_async_request,
    ):
        async with httpx.AsyncClient(transport=_pinned_transport()) as client:
            with pytest.raises(httpx.ReadTimeout) as raised:
                await client.get(_PINNED_TARGET.url)

    assert isinstance(raised.value, (httpx.TimeoutException, httpx.NetworkError))


@pytest.mark.asyncio
async def test_doh_resolver_fails_over_to_backup_endpoint():
    """主 DoH 节点超时或返回 502 时，自动切换备用 DoH 节点完成解析。"""

    requested_hosts: list[str] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requested_hosts.append(request.url.host)
        if request.url.host == "223.5.5.5":
            raise httpx.ReadTimeout("primary doh timeout", request=request)
        if request.url.host == "223.6.6.6":
            rtype = request.url.params.get("type")
            if rtype == "A":
                return httpx.Response(
                    200,
                    json={"Status": 0, "Answer": [{"type": 1, "data": "8.153.154.229"}]},
                    request=request,
                )
            return httpx.Response(200, json={"Status": 0, "Answer": []}, request=request)
        raise AssertionError(f"unexpected endpoint: {request.url}")

    resolver = CloudflareDohPublicResolver(transport=httpx.MockTransport(handler))
    addresses = await resolver.resolve("api.siliconflow.cn", 443)

    assert addresses == ("8.153.154.229",)
    assert "223.5.5.5" in requested_hosts
    assert "223.6.6.6" in requested_hosts
    assert "cloudflare-dns.com" not in requested_hosts


@pytest.mark.asyncio
async def test_doh_resolver_keeps_ipv4_result_when_aaaa_query_fails():
    """同节点 A 记录成功而 AAAA 记录超时失败时，仍保留并返回已得 IPv4 地址。"""

    async def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "223.5.5.5"
        if request.url.params.get("type") == "A":
            return httpx.Response(
                200,
                json={"Status": 0, "Answer": [{"type": 1, "data": "8.153.154.229"}]},
                request=request,
            )
        raise httpx.ReadTimeout("aaaa timeout", request=request)

    resolver = CloudflareDohPublicResolver(transport=httpx.MockTransport(handler))
    addresses = await resolver.resolve("api.siliconflow.cn", 443)

    assert addresses == ("8.153.154.229",)


@pytest.mark.asyncio
async def test_system_resolver_reuses_validated_stale_addresses_within_grace_window_only(
    monkeypatch,
):
    """新鲜缓存过期后实时解析抖动时，窗口内可复用已校验公网旧地址；超时或私网不复用。"""

    base = safe_http.time.monotonic()
    clock = [base]
    monkeypatch.setattr(safe_http.time, "monotonic", lambda: clock[0])

    class _DynamicFallback:
        def __init__(self) -> None:
            self.mode = "ok"
            self.calls = 0

        async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
            del hostname, port
            self.calls += 1
            if self.mode == "fail":
                raise OSError("doh unavailable")
            return ("8.153.154.229",)

    fallback = _DynamicFallback()
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        del hostname, port
        return ("198.18.0.10",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    # 1. 初次解析成功并入缓存。
    assert await resolver.resolve("stale-window.example.com", 443) == ("8.153.154.229",)
    assert fallback.calls == 1

    # 2. 新鲜 TTL（5 分钟）内直接命中缓存，不调用 DoH。
    clock[0] = base + 200.0
    fallback.mode = "fail"
    assert await resolver.resolve("stale-window.example.com", 443) == ("8.153.154.229",)
    assert fallback.calls == 1

    # 3. 超过新鲜 TTL、仍在 30 分钟宽限窗口内且实时 DoH 失败 -> 安全复用旧公网地址。
    clock[0] = base + 400.0
    assert await resolver.resolve("stale-window.example.com", 443) == ("8.153.154.229",)
    assert fallback.calls == 2

    # 4. 超出 30 分钟宽限窗口后 -> 不再复用旧地址，正常报错。
    clock[0] = base + 1850.0
    with pytest.raises(OSError, match="doh unavailable"):
        await resolver.resolve("stale-window.example.com", 443)
    assert fallback.calls == 3

    # 5. 私网地址绝不写入缓存，也不参与任何过期兜底。
    async def private_then_error(hostname: str, port: int) -> tuple[str, ...]:
        del hostname, port
        if fallback.mode == "private":
            return ("10.0.0.8",)
        raise OSError("system dns failure")

    monkeypatch.setattr(resolver, "_resolve_system", private_then_error)
    fallback.mode = "private"
    assert await resolver.resolve("private-no-stale.example.com", 443) == ("10.0.0.8",)
    fallback.mode = "fail"
    clock[0] += 1.0
    with pytest.raises(OSError, match="system dns failure"):
        await resolver.resolve("private-no-stale.example.com", 443)


@pytest.mark.asyncio
async def test_system_resolver_coalesces_concurrent_cache_misses(monkeypatch):
    """同一主机并发进入多个未命中请求时，只触发一次上游 DoH 查询并共享结果。"""

    class _SlowSingleflightFallback:
        def __init__(self) -> None:
            self.calls = 0

        async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
            del hostname, port
            self.calls += 1
            await asyncio.sleep(0.02)
            return ("8.153.154.229",)

    fallback = _SlowSingleflightFallback()
    resolver = SystemPublicResolver(fallback=fallback)

    async def fake_system_lookup(hostname: str, port: int) -> tuple[str, ...]:
        del hostname, port
        return ("198.18.0.22",)

    monkeypatch.setattr(resolver, "_resolve_system", fake_system_lookup)

    results = await asyncio.gather(
        *(resolver.resolve("singleflight.example.com", 443) for _ in range(4))
    )

    assert fallback.calls == 1
    assert all(result == ("8.153.154.229",) for result in results)
