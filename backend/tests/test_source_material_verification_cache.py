"""跨请求证明缓存的有界、可关与「不改判校验结果」行为。不连接测试库。

覆盖：
- ``enabled`` / ``CACHE_ENABLED`` 为假时始终重算，且不写缓存；
- 命中只由证据键决定：证据变化即重算，不返回旧结论；
- 只发布 None 与小型摘要；异常不发布，返回值原样透传；
- 单条超重、总条数与总重上限按 LRU 逐出，TTL 过期惰性回收；
- 校验器版本与 PyMuPDF 版本进入键，升级后自然失效；
- ``clear_verification_cache()`` 清空后无残留。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.imports import source_material_verification_cache as cache


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    """每个用例前后清空模块级缓存，避免用例间通过全局 LRU 互相影响。"""
    cache.clear_verification_cache()
    yield
    cache.clear_verification_cache()


def _counter(value="proof"):
    """返回（可调用对象，调用次数容器）；每次计算都计数并返回固定值。"""
    calls = []

    def compute():
        calls.append(1)
        return value

    return compute, calls


def test_disabled_always_recomputes_and_never_caches():
    """``enabled=False``（阶段一 memo 关闭）时每次都真算，不读也不写缓存。"""
    compute, calls = _counter()
    assert cache.cached_verification({"k": 1}, compute, enabled=False) == "proof"
    assert cache.cached_verification({"k": 1}, compute, enabled=False) == "proof"
    assert len(calls) == 2
    assert cache._proofs == {}


def test_cache_enabled_false_globally_forces_recompute(monkeypatch):
    """总开关 ``CACHE_ENABLED=False`` 时，即使调用方开启也必须重算。"""
    monkeypatch.setattr(cache, "CACHE_ENABLED", False)
    compute, calls = _counter()
    cache.cached_verification({"k": 1}, compute)
    cache.cached_verification({"k": 1}, compute)
    assert len(calls) == 2
    assert cache._proofs == {}


def test_same_evidence_hits_and_changed_evidence_recomputes():
    """同一证据命中一次；证据任意字段变化都必须重算，不能复用旧证明。"""
    compute, calls = _counter("sha-1")
    assert cache.cached_verification({"bundle_sha": "a", "job_id": "j"}, compute) == "sha-1"
    assert cache.cached_verification({"bundle_sha": "a", "job_id": "j"}, compute) == "sha-1"
    assert len(calls) == 1
    assert cache.cached_verification({"bundle_sha": "b", "job_id": "j"}, compute) == "sha-1"
    assert len(calls) == 2


def test_key_is_order_independent_but_type_sensitive():
    """证据是结构键：同名不同序仍命中，而类型不同的值不得混用。"""
    compute, calls = _counter()
    cache.cached_verification({"a": 1, "b": 2}, compute)
    cache.cached_verification({"b": 2, "a": 1}, compute)
    assert len(calls) == 1
    cache.cached_verification({"a": "1", "b": 2}, compute)
    assert len(calls) == 2


def test_none_is_cached_and_non_short_strings_are_not():
    """None 与不超过 256 字符的摘要可缓存；长串与其它类型只透传不入缓存。"""
    none_compute, none_calls = _counter(None)
    assert cache.cached_verification({"v": "none"}, none_compute) is None
    assert cache.cached_verification({"v": "none"}, none_compute) is None
    assert len(none_calls) == 1

    long_value = "x" * 257
    long_compute, long_calls = _counter(long_value)
    assert cache.cached_verification({"v": "long"}, long_compute) == long_value
    assert cache.cached_verification({"v": "long"}, long_compute) == long_value
    assert len(long_calls) == 2

    bool_compute, bool_calls = _counter(True)
    assert cache.cached_verification({"v": "bool"}, bool_compute) is True
    assert cache.cached_verification({"v": "bool"}, bool_compute) is True
    assert len(bool_calls) == 2


def test_exception_propagates_and_is_not_published():
    """计算抛错时原样抛出，且不留半成品；后续同证据必须重新计算。"""
    calls = []

    def boom():
        calls.append(1)
        raise RuntimeError("verify failed")

    with pytest.raises(RuntimeError, match="verify failed"):
        cache.cached_verification({"k": "boom"}, boom)
    assert cache._proofs == {}
    with pytest.raises(RuntimeError, match="verify failed"):
        cache.cached_verification({"k": "boom"}, boom)
    assert len(calls) == 2


def test_oversized_evidence_entry_is_computed_but_not_cached(monkeypatch):
    """单条证据超过 ``MAX_ENTRY_WEIGHT`` 时直接计算，不占用全局容量。"""
    monkeypatch.setattr(cache, "MAX_ENTRY_WEIGHT", 32)
    compute, calls = _counter()
    cache.cached_verification({"payload": "y" * 512}, compute)
    cache.cached_verification({"payload": "y" * 512}, compute)
    assert len(calls) == 2
    assert cache._proofs == {}


def test_entry_count_limit_evicts_least_recently_used(monkeypatch):
    """条数上限生效，且逐出的是最久未用的键（命中会刷新次序）。"""
    monkeypatch.setattr(cache, "MAX_ENTRIES", 2)
    compute, calls = _counter()
    cache.cached_verification({"k": "a"}, compute)
    cache.cached_verification({"k": "b"}, compute)
    # 命中 a，使 b 成为最久未用。
    cache.cached_verification({"k": "a"}, compute)
    cache.cached_verification({"k": "c"}, compute)
    assert len(cache._proofs) == 2
    assert len(calls) == 3
    # a、c 仍命中；b 已被逐出需要重算。
    cache.cached_verification({"k": "a"}, compute)
    cache.cached_verification({"k": "c"}, compute)
    assert len(calls) == 3
    cache.cached_verification({"k": "b"}, compute)
    assert len(calls) == 4


def test_total_weight_limit_evicts_oldest_entries(monkeypatch):
    """总重上限生效：写入新条目时按 LRU 释放到容量以内，且总重与表同步。"""
    monkeypatch.setattr(cache, "MAX_WEIGHT", 400)
    payload = "z" * 100
    compute, calls = _counter()
    for index in range(6):
        cache.cached_verification({"k": index, "payload": payload}, compute)
    assert cache._weight <= 400
    assert len(cache._proofs) <= 3
    assert cache._weight == sum(proof.weight for proof in cache._proofs.values())


def test_ttl_expiry_recomputes_and_reclaims_weight(monkeypatch):
    """超过 TTL 的条目在下一次调用时被回收，同键重新计算。"""
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(cache, "time", SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(cache, "TTL_SECONDS", 10)
    compute, calls = _counter()
    cache.cached_verification({"k": "ttl"}, compute)
    clock.now += 5
    cache.cached_verification({"k": "ttl"}, compute)
    assert len(calls) == 1
    clock.now += 6
    cache.cached_verification({"k": "ttl"}, compute)
    assert len(calls) == 2
    assert len(cache._proofs) == 1
    assert cache._weight == sum(proof.weight for proof in cache._proofs.values())


def test_validator_and_engine_versions_are_part_of_the_key(monkeypatch):
    """校验器或 PyMuPDF 版本变化必须让旧证明失效，不能跨版本复用。"""
    compute, calls = _counter()
    cache.cached_verification({"k": "ver"}, compute)
    assert len(calls) == 1
    monkeypatch.setattr(cache, "VALIDATOR_VERSION", "source-material-proof-v2")
    cache.cached_verification({"k": "ver"}, compute)
    assert len(calls) == 2
    monkeypatch.setattr(cache, "pymupdf", SimpleNamespace(VersionBind="9.9.9"))
    cache.cached_verification({"k": "ver"}, compute)
    assert len(calls) == 3


def test_clear_releases_every_entry_and_weight():
    """``clear_verification_cache()`` 之后表与总重都归零，同证据重新计算。"""
    compute, calls = _counter()
    cache.cached_verification({"k": "clear"}, compute)
    assert len(cache._proofs) == 1 and cache._weight > 0
    cache.clear_verification_cache()
    assert cache._proofs == {}
    assert cache._weight == 0
    cache.cached_verification({"k": "clear"}, compute)
    assert len(calls) == 2


def test_unserializable_evidence_fails_loudly_instead_of_degrading():
    """证据含非 JSON 值时抛错，而不是悄悄降级成「永远重算」的静默路径。"""
    compute, calls = _counter()
    with pytest.raises(TypeError):
        cache.cached_verification({"k": object()}, compute)
    assert calls == []
