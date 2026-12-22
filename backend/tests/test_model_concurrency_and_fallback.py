"""第二批稳定性增强测试：跨进程出站并发限流器与生产主网关 ModelBindingFallback。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone

import httpx
import pytest
from cryptography.fernet import Fernet
from pydantic_settings import EnvSettingsSource
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy import select

from app.clients.concurrency_limiter import (
    ConcurrencyLimits,
    InMemorySlotBackend,
    OutboundConcurrencyLimiter,
    RedisSlotBackend,
)
from app.clients.retry_policy import is_fallback_eligible_error
from app.config import Settings, settings
from app.models import (
    ModelBinding,
    ModelBindingFallback,
    ModelCallAttempt,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
)
from app.services.secrets import encrypt_secret
from app.services.settings.model_providers import (
    ModelProviderHttpGateway,
    _messages_contain_images,
)
from app.services.settings.usage_accounting import ModelCallContext

OPERATOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000bb")


class _StaticResolver:
    async def resolve(self, hostname: str, port: int) -> list[str]:
        del hostname, port
        return ["93.184.216.34"]


class _FailingBackend:
    def try_acquire(self, buckets, *, owner, lease_ms):
        del buckets, owner, lease_ms
        raise RedisConnectionError("redis down")

    def release(self, keys, *, owner):
        del keys, owner
        raise RedisConnectionError("redis down")


# --- 1. 跨进程出站并发限流器 ---------------------------------------------------


def test_provider_outbound_default_and_environment_override(monkeypatch):
    monkeypatch.delenv("LLM_OUTBOUND_PROVIDER_MAX_CONCURRENCY", raising=False)
    assert Settings.model_fields["LLM_OUTBOUND_PROVIDER_MAX_CONCURRENCY"].default == ConcurrencyLimits().provider_max == 12
    monkeypatch.setenv("LLM_OUTBOUND_PROVIDER_MAX_CONCURRENCY", "16")
    assert int(EnvSettingsSource(Settings)()["LLM_OUTBOUND_PROVIDER_MAX_CONCURRENCY"]) == 16


@pytest.mark.asyncio
async def test_concurrency_limiter_caps_provider_and_releases_slots():
    backend = InMemorySlotBackend()
    limiter = OutboundConcurrencyLimiter(
        backend,
        limits=ConcurrencyLimits(provider_max=2, layout_max=1, poll_interval_seconds=0.01),
        rng=lambda _a, _b: 0.0,
    )
    provider_id = uuid.uuid4()
    in_flight = 0
    peak = 0

    async def worker():
        nonlocal in_flight, peak
        deadline = asyncio.get_running_loop().time() + 2.0
        async with limiter.slot(
            provider_id=provider_id,
            purpose="question_extract_vision",
            deadline=deadline,
        ) as acquired:
            assert acquired is True
            in_flight += 1
            peak = max(peak, in_flight)
            await asyncio.sleep(0.05)
            in_flight -= 1

    await asyncio.gather(*(worker() for _ in range(6)))

    assert peak == 2
    assert in_flight == 0
    assert backend.active_count(f"math-agent:llm-outbound:provider:{provider_id}") == 0


@pytest.mark.asyncio
async def test_concurrency_limiter_multi_bucket_atomic_no_provider_leak_when_layout_full():
    """question_layout 槽满时不得半占 provider 槽，其他用途仍可立即使用 provider 剩余配额。"""

    backend = InMemorySlotBackend()
    limiter = OutboundConcurrencyLimiter(
        backend,
        limits=ConcurrencyLimits(provider_max=4, layout_max=1, poll_interval_seconds=0.02),
        rng=lambda _a, _b: 0.0,
    )
    provider_id = uuid.uuid4()
    provider_key = f"math-agent:llm-outbound:provider:{provider_id}"
    layout_key = "math-agent:llm-outbound:purpose:question_layout"
    hold_layout = asyncio.Event()
    layout1_entered = asyncio.Event()

    async def hold_first_layout():
        deadline = asyncio.get_running_loop().time() + 2.0
        async with limiter.slot(
            provider_id=provider_id, purpose="question_layout", deadline=deadline
        ):
            layout1_entered.set()
            await hold_layout.wait()

    task1 = asyncio.create_task(hold_first_layout())
    await layout1_entered.wait()

    # 第二个 layout 请求因为 layout_max=1 必须等待，但不能多占 provider 槽。
    async def second_layout():
        deadline = asyncio.get_running_loop().time() + 0.08
        async with limiter.slot(
            provider_id=provider_id, purpose="question_layout", deadline=deadline
        ):
            pass

    task2 = asyncio.create_task(second_layout())
    await asyncio.sleep(0.03)
    assert backend.active_count(layout_key) == 1
    assert backend.active_count(provider_key) == 1

    # 与此同时，其他用途（非 layout）仍能立即拿到同一 provider 的槽位。
    deadline = asyncio.get_running_loop().time() + 1.0
    async with limiter.slot(
        provider_id=provider_id, purpose="question_extract_vision", deadline=deadline
    ) as acquired:
        assert acquired is True
        assert backend.active_count(provider_key) == 2

    with pytest.raises(TimeoutError, match="llm_concurrency_wait_timeout"):
        await task2

    hold_layout.set()
    await task1
    assert backend.active_count(layout_key) == 0
    assert backend.active_count(provider_key) == 0


@pytest.mark.asyncio
async def test_concurrency_limiter_recovers_expired_lease_and_releases_on_cancel():
    now = [100.0]
    backend = InMemorySlotBackend(clock=lambda: now[0])
    limiter = OutboundConcurrencyLimiter(
        backend,
        limits=ConcurrencyLimits(provider_max=1, layout_max=1, poll_interval_seconds=0.01),
        rng=lambda _a, _b: 0.0,
    )
    provider_id = uuid.uuid4()
    provider_key = f"math-agent:llm-outbound:provider:{provider_id}"

    # 模拟崩溃的进程留下 1 秒后过期的僵尸槽位。
    ok, _ = backend.try_acquire([(provider_key, 1)], owner="crashed-worker", lease_ms=1000)
    assert ok is True
    assert backend.active_count(provider_key) == 1

    # 时钟推进超过租约后，新请求应自动回收并占槽。
    now[0] += 1.5
    entered = asyncio.Event()

    async def cancellable_holder():
        deadline = asyncio.get_running_loop().time() + 2.0
        async with limiter.slot(
            provider_id=provider_id, purpose="question_review", deadline=deadline
        ):
            entered.set()
            await asyncio.sleep(10.0)

    task = asyncio.create_task(cancellable_holder())
    await entered.wait()
    assert backend.active_count(provider_key) == 1
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    # 取消后必须释放槽位，不泄漏。
    assert backend.active_count(provider_key) == 0


@pytest.mark.asyncio
async def test_concurrency_limiter_fails_open_when_redis_unavailable():
    limiter = OutboundConcurrencyLimiter(
        _FailingBackend(),
        limits=ConcurrencyLimits(provider_max=1, layout_max=1, poll_interval_seconds=0.01),
    )
    deadline = asyncio.get_running_loop().time() + 1.0
    async with limiter.slot(
        provider_id=uuid.uuid4(), purpose="question_layout", deadline=deadline
    ) as acquired:
        assert acquired is False


@pytest.mark.asyncio
async def test_redis_slot_backend_lua_scripts_against_live_redis_when_available():
    """若本机测试 Redis 可达，实测真实 Lua 多桶原子脚本与释放；不可达时跳过。"""
    import redis

    redis_url = settings.MODEL_HUB_TEST_REDIS_URL or settings.REDIS_URL
    if not redis_url:
        pytest.skip("no redis url configured")
    client = redis.Redis.from_url(
        redis_url, socket_connect_timeout=0.3, socket_timeout=0.3
    )
    try:
        client.ping()
    except Exception:
        pytest.skip("redis not reachable in current environment")

    prefix = f"math-agent:test-limiter:{uuid.uuid4().hex[:8]}"
    k_provider = f"{prefix}:provider:p1"
    k_layout = f"{prefix}:purpose:question_layout"
    backend = RedisSlotBackend(redis_client=client)
    try:
        ok1, _ = backend.try_acquire(
            [(k_provider, 2), (k_layout, 1)], owner="w1", lease_ms=10_000
        )
        assert ok1 is True
        # layout 已满 1，尝试同时占两桶必须整体拒绝且不消耗 provider 剩余配额。
        ok2, retry2 = backend.try_acquire(
            [(k_provider, 2), (k_layout, 1)], owner="w2", lease_ms=10_000
        )
        assert ok2 is False
        assert retry2 > 0
        # 单独申请 provider 桶仍可拿到第 2 个槽。
        ok3, _ = backend.try_acquire([(k_provider, 2)], owner="w3", lease_ms=10_000)
        assert ok3 is True

        backend.release([k_provider, k_layout], owner="w1")
        backend.release([k_provider], owner="w3")
        assert client.zcard(k_provider) == 0
        assert client.zcard(k_layout) == 0
    finally:
        client.delete(k_provider, k_layout)
        client.close()


# --- 2. ModelBindingFallback 辅助函数与判定 ------------------------------------


def test_is_fallback_eligible_error_and_image_detection():
    req = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    for status in (401, 402, 403, 408, 429, 500, 502, 503, 504):
        err = httpx.HTTPStatusError(
            "err", request=req, response=httpx.Response(status, request=req)
        )
        assert is_fallback_eligible_error(err) is True, f"status {status} should trigger fallback"

    for status in (400, 404, 413, 422):
        err = httpx.HTTPStatusError(
            "err", request=req, response=httpx.Response(status, request=req)
        )
        assert is_fallback_eligible_error(err) is False, f"status {status} must not trigger fallback"

    assert is_fallback_eligible_error(TimeoutError("t")) is True
    assert is_fallback_eligible_error(ValueError("incomplete_sse_stream")) is True
    assert is_fallback_eligible_error(ValueError("sse_stream_error")) is True
    assert is_fallback_eligible_error(ValueError("response_too_large")) is False
    assert is_fallback_eligible_error(asyncio.CancelledError()) is False

    assert _messages_contain_images([{"role": "user", "content": "纯文本"}]) is False
    assert (
        _messages_contain_images(
            [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "看图"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                    ],
                }
            ]
        )
        is True
    )


# --- 3. 主网关 ModelProviderHttpGateway.chat 集成测试 ---------------------------


def _seed_primary_and_fallback(
    session,
    *,
    primary_url: str = "https://primary.example.invalid/v1",
    fallback_url: str = "https://fallback.example.invalid/v1",
    fallback_model: str = "fallback-vision-model",
    fallback_supports_images: bool | None = True,
    fallback_provider_enabled: bool = True,
    fallback_revision_revoked: bool = False,
    with_fallback: bool = True,
    purpose: str = "question_extract_vision",
):
    if not settings.MODEL_SECRET_ENCRYPTION_KEY.strip():
        settings.MODEL_SECRET_ENCRYPTION_KEY = Fernet.generate_key().decode()

    p1 = ModelProvider(
        display_name=f"primary-{uuid.uuid4().hex[:6]}",
        provider_type="openai_compatible",
        api_base_url=primary_url,
        api_key_ciphertext=encrypt_secret("sk-primary-secret"),
        api_key_mask="sk-***p1",
        is_enabled=True,
        version=1,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    p2 = ModelProvider(
        display_name=f"fallback-{uuid.uuid4().hex[:6]}",
        provider_type="openai_compatible",
        api_base_url=fallback_url,
        api_key_ciphertext=encrypt_secret("sk-fallback-secret"),
        api_key_mask="sk-***p2",
        is_enabled=fallback_provider_enabled,
        version=1,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    session.add_all([p1, p2])
    session.flush()

    r1 = ModelProviderRevision(
        provider_id=p1.id,
        provider_version=1,
        provider_type=p1.provider_type,
        api_base_url=primary_url,
        api_key_ciphertext=p1.api_key_ciphertext,
        api_key_mask=p1.api_key_mask,
        api_style="chat_completions",
        model_configs=[{"id": "primary-model", "supports_images": True}],
        created_by=OPERATOR_ID,
    )
    r2 = ModelProviderRevision(
        provider_id=p2.id,
        provider_version=1,
        provider_type=p2.provider_type,
        api_base_url=fallback_url,
        api_key_ciphertext=p2.api_key_ciphertext,
        api_key_mask=p2.api_key_mask,
        api_style="chat_completions",
        model_configs=[
            {"id": fallback_model, "supports_images": bool(fallback_supports_images)}
        ],
        created_by=OPERATOR_ID,
        revoked_at=datetime.now(timezone.utc) if fallback_revision_revoked else None,
    )
    session.add_all([r1, r2])
    session.flush()

    session.add_all(
        [
            ModelProviderModel(
                provider_id=p1.id,
                model_id="primary-model",
                display_name="primary-model",
                max_output_tokens=4096,
                context_window=64000,
                supports_images=True,
                is_configured=True,
            ),
            ModelProviderModel(
                provider_id=p2.id,
                model_id=fallback_model,
                display_name=fallback_model,
                max_output_tokens=8192,
                context_window=128000,
                supports_images=fallback_supports_images,
                is_configured=True,
            ),
        ]
    )
    binding = ModelBinding(
        purpose=purpose,
        status=ModelBindingStatus.active,
        provider_id=p1.id,
        provider_revision_id=r1.id,
        model_name="primary-model",
        parameters={},
        config_version=1,
        is_enabled=True,
        created_by=OPERATOR_ID,
        updated_by=OPERATOR_ID,
    )
    session.add(binding)
    session.flush()

    if with_fallback:
        session.add(
            ModelBindingFallback(
                binding_id=binding.id,
                provider_revision_id=r2.id,
                model_name=fallback_model,
                parameters={},
                prompt_version="v1",
                output_schema_version="v1",
                approved_by=OPERATOR_ID,
                approved_at=datetime.now(timezone.utc),
            )
        )
        session.flush()

    return p1, r1, p2, r2, binding


@pytest.mark.asyncio
async def test_gateway_chat_records_primary_and_approved_fallback_once(
    clean_business_tables, sync_session_factory, monkeypatch
):
    """主模型 503 时自动切换已审批备用模型，校验两次出站的模型、凭据、额度释放。"""
    with sync_session_factory() as session:
        p1, r1, p2, r2, binding = _seed_primary_and_fallback(session)
        p1_id, r1_id, p2_id, r2_id, binding_id = p1.id, r1.id, p2.id, r2.id, binding.id
        session.commit()

    seen_hosts: list[tuple[str, str, int]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode())
        seen_hosts.append((request.url.host, body["model"], body["max_tokens"]))
        if request.url.host == "primary.example.invalid":
            return httpx.Response(503, json={"error": "primary overloaded"})
        assert request.url.host == "fallback.example.invalid"
        assert request.headers["authorization"] == "Bearer sk-fallback-secret"
        return httpx.Response(
            200,
            json={
                "id": "fb-1",
                "model": "fallback-vision-model",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"ok":true}'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            },
        )

    backend = InMemorySlotBackend()
    limiter = OutboundConcurrencyLimiter(
        backend, limits=ConcurrencyLimits(provider_max=2, layout_max=1)
    )
    gateway = ModelProviderHttpGateway(
        resolver=_StaticResolver(),
        transport=httpx.MockTransport(handler),
        runtime_session_factory=sync_session_factory,
        concurrency_limiter=limiter,
    )
    usage = ModelCallContext(
        role="question_extract_vision", purpose="question_extract_vision",
        provider_id=p1_id,
        binding_id=binding_id,
        revision_id=r1_id,
    )

    payload = await gateway.chat(
        api_url="https://primary.example.invalid/v1",
        api_key="sk-primary-secret",
        model="primary-model",
        messages=[{"role": "user", "content": "hi"}],
        timeout_seconds=30.0,
        context=usage,
    )

    assert payload["choices"][0]["message"]["content"] == '{"ok":true}'
    assert seen_hosts == [
        ("primary.example.invalid", "primary-model", 4096),
        ("fallback.example.invalid", "fallback-vision-model", 8192),
    ]
    assert backend.active_count(f"math-agent:llm-outbound:provider:{p1_id}") == 0
    assert backend.active_count(f"math-agent:llm-outbound:provider:{p2_id}") == 0

    with sync_session_factory() as session:
        primary, fallback = session.scalars(
            select(ModelCallAttempt)
            .where(ModelCallAttempt.logical_call_id == usage.logical_call_id)
            .order_by(ModelCallAttempt.created_at)
        ).all()
        assert (primary.provider_id, primary.revision_id, primary.status, primary.fallback_reason) == (
            p1_id, r1_id, "upstream_http_5xx", None
        )
        assert (fallback.provider_id, fallback.revision_id, fallback.status, fallback.fallback_reason) == (
            p2_id, r2_id, "succeeded", "approved_fallback"
        )
        assert (fallback.input_tokens, fallback.output_tokens, fallback.token_usage) == (100, 50, 150)


@pytest.mark.asyncio
async def test_gateway_chat_skips_fallback_when_image_input_incompatible(
    clean_business_tables, sync_session_factory, monkeypatch
):
    """请求带图但备用模型不支持图片时，拒绝降级并抛出主异常。"""
    with sync_session_factory() as session:
        p1, r1, _p2, _r2, binding = _seed_primary_and_fallback(
            session, fallback_supports_images=False
        )
        p1_id, r1_id, binding_id = p1.id, r1.id, binding.id
        session.commit()


    called_hosts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called_hosts.append(request.url.host)
        return httpx.Response(503, json={"error": "down"})

    gateway = ModelProviderHttpGateway(
        resolver=_StaticResolver(),
        transport=httpx.MockTransport(handler),
        runtime_session_factory=sync_session_factory,
    )
    usage = ModelCallContext(
        role="question_extract_vision", purpose="question_extract_vision",
        provider_id=p1_id,
        binding_id=binding_id,
        revision_id=r1_id,
    )

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await gateway.chat(
            api_url="https://primary.example.invalid/v1",
            api_key="sk-primary-secret",
            model="primary-model",
            messages=[
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "识别图片"},
                        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
                    ],
                }
            ],
            timeout_seconds=30.0,
            context=usage,
        )

    assert exc_info.value.response.status_code == 503
    assert called_hosts == ["primary.example.invalid"]


@pytest.mark.asyncio
async def test_gateway_chat_does_not_fallback_on_400_or_disabled_or_revoked_fallback(
    clean_business_tables, sync_session_factory, monkeypatch
):
    """400 参数错误、备用停用、备用版本吊销时均不得执行降级。"""

    for case_name, purpose, primary_status, fb_enabled, fb_revoked in (
        ("client_400", "question_extract_vision", 400, True, False),
        ("disabled_provider", "question_extract_text", 503, False, False),
        ("revoked_revision", "question_review", 503, True, True),
    ):
        with sync_session_factory() as session:
            p1, r1, _p2, _r2, binding = _seed_primary_and_fallback(
                session,
                purpose=purpose,
                fallback_provider_enabled=fb_enabled,
                fallback_revision_revoked=fb_revoked,
            )
            p1_id, r1_id, binding_id = p1.id, r1.id, binding.id
            session.commit()

        called_hosts: list[str] = []

        def handler(request: httpx.Request, status=primary_status) -> httpx.Response:
            called_hosts.append(request.url.host)
            return httpx.Response(status, json={"error": case_name})

        gateway = ModelProviderHttpGateway(
            resolver=_StaticResolver(),
            transport=httpx.MockTransport(handler),
            runtime_session_factory=sync_session_factory,
        )
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            await gateway.chat(
                api_url="https://primary.example.invalid/v1",
                api_key="sk-primary-secret",
                model="primary-model",
                messages=[{"role": "user", "content": "hi"}],
                timeout_seconds=30.0,
                context=ModelCallContext(
                    role=purpose, purpose=purpose,
                    provider_id=p1_id,
                    binding_id=binding_id,
                    revision_id=r1_id,
                ),
            )
        assert exc_info.value.response.status_code == primary_status
        assert called_hosts == ["primary.example.invalid"], f"case {case_name} unexpectedly called fallback"


@pytest.mark.asyncio
async def test_gateway_chat_preserves_retryable_primary_error_when_fallback_fails_with_401(
    clean_business_tables, sync_session_factory, monkeypatch
):
    """主模型 503、备用 401 时，记录两次遥测但向上保留主模型 503，避免误触发上层 4xx 快速放弃。"""
    with sync_session_factory() as session:
        p1, r1, p2, _r2, binding = _seed_primary_and_fallback(session)
        p1_id, r1_id, binding_id = p1.id, r1.id, binding.id
        session.commit()


    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "primary.example.invalid":
            return httpx.Response(503, json={"error": "primary transient"})
        return httpx.Response(401, json={"error": "fallback bad key"})

    gateway = ModelProviderHttpGateway(
        resolver=_StaticResolver(),
        transport=httpx.MockTransport(handler),
        runtime_session_factory=sync_session_factory,
    )

    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await gateway.chat(
            api_url="https://primary.example.invalid/v1",
            api_key="sk-primary-secret",
            model="primary-model",
            messages=[{"role": "user", "content": "hi"}],
            timeout_seconds=30.0,
            context=ModelCallContext(
                role="question_extract_vision", purpose="question_extract_vision",
                provider_id=p1_id,
                binding_id=binding_id,
                revision_id=r1_id,
            ),
        )

    assert exc_info.value.response.status_code == 503


@pytest.mark.asyncio
async def test_gateway_chat_uses_fallback_after_primary_timeout_and_noop_without_fallback(
    clean_business_tables, sync_session_factory, monkeypatch
):
    """主调用超时耗尽预算后仍可给备用分配受限应急窗口完成降级；未配置备用时直接抛出主异常。"""
    with sync_session_factory() as session:
        p1, r1, _p2, _r2, binding_with_fb = _seed_primary_and_fallback(session, with_fallback=True)
        p1_id, r1_id, fb_binding_id = p1.id, r1.id, binding_with_fb.id
        p3, r3, _p4, _r4, binding_no_fb = _seed_primary_and_fallback(
            session,
            purpose="question_review",
            with_fallback=False,
        )
        p3_id, r3_id, no_fb_binding_id = p3.id, r3.id, binding_no_fb.id
        session.commit()


    async def timeout_then_ok(request: httpx.Request) -> httpx.Response:
        if request.url.host == "primary.example.invalid":
            await asyncio.sleep(0.25)
            return httpx.Response(200, json={})
        return httpx.Response(
            200,
            json={
                "id": "fb-timeout-ok",
                "model": "fallback-vision-model",
                "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": '{"rescued":true}'}}],
            },
        )

    gateway = ModelProviderHttpGateway(
        resolver=_StaticResolver(),
        transport=httpx.MockTransport(timeout_then_ok),
        runtime_session_factory=sync_session_factory,
    )
    payload = await gateway.chat(
        api_url="https://primary.example.invalid/v1",
        api_key="sk-primary-secret",
        model="primary-model",
        messages=[{"role": "user", "content": "hi"}],
        timeout_seconds=0.1,
        context=ModelCallContext(
            role="question_extract_vision", purpose="question_extract_vision",
            provider_id=p1_id,
            binding_id=fb_binding_id,
            revision_id=r1_id,
        ),
    )
    assert payload["choices"][0]["message"]["content"] == '{"rescued":true}'

    # 未配置备用时，503 直接抛出，只记录 1 条 attempt。
    gateway_no_fb = ModelProviderHttpGateway(
        resolver=_StaticResolver(),
        transport=httpx.MockTransport(lambda _req: httpx.Response(503, json={"error": "down"})),
        runtime_session_factory=sync_session_factory,
    )
    with pytest.raises(httpx.HTTPStatusError) as exc_info:
        await gateway_no_fb.chat(
            api_url="https://primary.example.invalid/v1",
            api_key="sk-primary-secret",
            model="primary-model",
            messages=[{"role": "user", "content": "hi"}],
            timeout_seconds=10.0,
            context=ModelCallContext(
                role="question_review", purpose="question_review",
                provider_id=p3_id,
                binding_id=no_fb_binding_id,
                revision_id=r3_id,
            ),
        )
    assert exc_info.value.response.status_code == 503


@pytest.mark.asyncio
async def test_gateway_chat_require_confirmed_failure_keeps_primary_503_on_fallback_403_and_surfaces_uncertain_500(
    clean_business_tables, sync_session_factory
):
    """require_confirmed_failure=True 时：备用明确拒绝(403)重抛主 503；备用回执不确定(500)保留备用异常。"""
    with sync_session_factory() as session:
        p1, r1, _p2, _r2, binding = _seed_primary_and_fallback(session)
        p1_id, r1_id, binding_id = p1.id, r1.id, binding.id
        session.commit()

    for fallback_status, expected_status in ((403, 503), (500, 500)):
        def handler(request: httpx.Request, fb_status: int = fallback_status) -> httpx.Response:
            if request.url.host == "primary.example.invalid":
                return httpx.Response(503, json={"error": "primary transient"})
            return httpx.Response(fb_status, json={"error": f"fallback {fb_status}"})

        gateway = ModelProviderHttpGateway(
            resolver=_StaticResolver(),
            transport=httpx.MockTransport(handler),
            runtime_session_factory=sync_session_factory,
        )
        with pytest.raises(httpx.HTTPStatusError) as exc_info:
            await gateway.chat(
                api_url="https://primary.example.invalid/v1",
                api_key="sk-primary-secret",
                model="primary-model",
                messages=[{"role": "user", "content": "hi"}],
                timeout_seconds=30.0,
                context=ModelCallContext(
                    role="question_extract_vision",
                    purpose="question_extract_vision",
                    require_confirmed_failure=True,
                    provider_id=p1_id,
                    binding_id=binding_id,
                    revision_id=r1_id,
                ),
            )
        assert exc_info.value.response.status_code == expected_status
