"""运行时选择缓存的有界失效与故障收敛。"""

from __future__ import annotations

import concurrent.futures
import json
import uuid

import pytest
from celery.signals import worker_process_init, worker_process_shutdown

from app.services.settings.purpose_controls import PurposeSelection
from app.services.settings.runtime_selection import RuntimeSelectionCache
from app.tasks import celery_app as celery_runtime
from app.utils.errors import BusinessError, ErrorCode


class MutableClock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


class InlineExecutor:
    def submit(self, fn, /, *args):
        future = concurrent.futures.Future()
        try:
            future.set_result(fn(*args))
        except Exception as exc:  # noqa: BLE001 - preserve loader behavior in tests.
            future.set_exception(exc)
        return future


class TimeoutFuture:
    def __init__(self) -> None:
        self.timeout = None

    def result(self, timeout):
        self.timeout = timeout
        raise concurrent.futures.TimeoutError()


class TimeoutExecutor:
    def __init__(self) -> None:
        self.future = TimeoutFuture()

    def submit(self, _fn, /, *_args):
        return self.future


def _selection(generation: int = 1) -> PurposeSelection:
    return PurposeSelection(
        purpose="llm_analyzer",
        mode="managed",
        generation=generation,
        binding_id=uuid.uuid4(),
        provider_revision_id=uuid.uuid4(),
    )


def test_ttl_is_measured_from_before_database_read_not_after_it():
    clock = MutableClock()
    calls = 0

    def loader(_purpose: str) -> PurposeSelection:
        nonlocal calls
        calls += 1
        clock.value += 1.5
        return _selection(calls)

    cache = RuntimeSelectionCache(
        loader=loader, clock=clock, executor=InlineExecutor(), ttl_seconds=2.0
    )

    assert cache.get_cached_selection("llm_analyzer").generation == 1
    clock.value = 1.9
    assert cache.get_cached_selection("llm_analyzer").generation == 1
    clock.value = 2.01
    assert cache.get_cached_selection("llm_analyzer").generation == 2
    assert calls == 2


def test_database_deadline_fails_closed_without_sleeping():
    executor = TimeoutExecutor()
    cache = RuntimeSelectionCache(loader=lambda _purpose: _selection(), executor=executor)

    with pytest.raises(BusinessError) as exc_info:
        cache.get_cached_selection("llm_analyzer")

    assert exc_info.value.code is ErrorCode.CONFIG_UNAVAILABLE
    assert executor.future.timeout == 1.0


def test_loader_failure_never_uses_a_stale_selection():
    clock = MutableClock()
    cache = RuntimeSelectionCache(
        loader=lambda _purpose: _selection(), clock=clock, executor=InlineExecutor()
    )
    assert cache.get_cached_selection("llm_analyzer").generation == 1

    clock.value = 2.1
    cache._loader = lambda _purpose: (_ for _ in ()).throw(RuntimeError("database down"))
    with pytest.raises(BusinessError) as exc_info:
        cache.get_cached_selection("llm_analyzer")

    assert exc_info.value.code is ErrorCode.CONFIG_UNAVAILABLE


def test_pubsub_generation_only_accelerates_invalidation_and_old_event_is_safe():
    clock = MutableClock()
    cache = RuntimeSelectionCache(
        loader=lambda _purpose: _selection(5), clock=clock, executor=InlineExecutor()
    )
    assert cache.get_cached_selection("llm_analyzer").generation == 5

    cache.handle_invalidation_message(json.dumps({"purpose": "llm_analyzer", "generation": 4}))
    assert cache.get_cached_selection("llm_analyzer").generation == 5

    cache.handle_invalidation_message({"data": b'{"purpose":"llm_analyzer","generation":6}'})
    assert cache._cache == {}
    cache.handle_invalidation_message("not-json")
    cache.handle_invalidation_message(json.dumps({"purpose": "llm_analyzer", "generation": -1}))


def test_publish_is_best_effort_and_uses_injected_redis_only_when_called():
    published = []

    class FakeRedis:
        def publish(self, channel, message):
            published.append((channel, json.loads(message)))

        def close(self):
            published.append(("closed", None))

    cache = RuntimeSelectionCache(
        loader=lambda _purpose: _selection(),
        executor=InlineExecutor(),
        redis_factory=FakeRedis,
    )

    cache.publish_invalidation("llm_analyzer", 8)

    assert published == [
        ("math-agent:model-purpose-invalidation", {"purpose": "llm_analyzer", "generation": 8}),
        ("closed", None),
    ]


def test_listener_uses_injected_event_and_redis_without_a_real_wait():
    clock = MutableClock()
    events = []

    class FakeEvent:
        stopped = False

        def clear(self):
            self.stopped = False

        def set(self):
            self.stopped = True

        def is_set(self):
            return self.stopped

    stop_event = FakeEvent()

    class FakePubSub:
        def subscribe(self, channel):
            events.append(("subscribe", channel))

        def get_message(self, timeout):
            events.append(("get_message", timeout))
            stop_event.set()
            return {"data": b'{"purpose":"llm_analyzer","generation":6}'}

        def close(self):
            events.append(("pubsub_close", None))

    class FakeRedis:
        def pubsub(self, **kwargs):
            events.append(("pubsub", kwargs))
            return FakePubSub()

        def close(self):
            events.append(("redis_close", None))

    cache = RuntimeSelectionCache(
        loader=lambda _purpose: _selection(5),
        clock=clock,
        executor=InlineExecutor(),
        redis_factory=FakeRedis,
        stop_event_factory=lambda: stop_event,
    )
    cache.get_cached_selection("llm_analyzer")
    cache._listen_for_invalidations()

    assert cache._cache == {}
    assert events == [
        ("pubsub", {"ignore_subscribe_messages": True}),
        ("subscribe", "math-agent:model-purpose-invalidation"),
        ("get_message", 0.2),
        ("pubsub_close", None),
        ("redis_close", None),
    ]


def test_celery_process_lifecycle_starts_and_stops_the_listener(monkeypatch):
    calls = []
    monkeypatch.setattr(celery_runtime.runtime_selection_cache, "start", lambda: calls.append("start"))
    monkeypatch.setattr(celery_runtime.runtime_selection_cache, "close", lambda: calls.append("close"))

    worker_process_init.send(sender=celery_runtime.celery_app)
    worker_process_shutdown.send(sender=celery_runtime.celery_app)

    assert calls == ["start", "close"]
