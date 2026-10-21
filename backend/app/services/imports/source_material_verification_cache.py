"""有界的纯派生成功证明；不保存材料、ORM、身份或授权结果。

只在同步、无 await 的校验段调用：先完整计算，再原子发布。TTL 仅回收，
正确性来自调用方每请求读取真实字节和包含全部输入的证据键。
"""
from __future__ import annotations

import hashlib
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, TypeVar

import pymupdf

VALIDATOR_VERSION = "source-material-proof-v1.1"
CACHE_ENABLED = True
MAX_ENTRIES = 128
MAX_WEIGHT = 8 * 1024 * 1024
MAX_ENTRY_WEIGHT = 64 * 1024
TTL_SECONDS = 300
T = TypeVar("T", str, type(None))


@dataclass(frozen=True)
class _Proof:
    created: float
    weight: int
    value: str | None


_proofs: OrderedDict[str, _Proof] = OrderedDict()
_weight = 0


def clear_verification_cache() -> None:
    global _weight
    _proofs.clear()
    _weight = 0


def cached_verification(evidence: dict, compute: Callable[[], T], *, enabled: bool = True) -> T:
    """失败、执行中和超限均不发布；只缓存 None/小型摘要，不缓存输入正文。"""
    global _weight
    if not enabled or not CACHE_ENABLED:
        return compute()
    serialized = json.dumps(
        {"validator": VALIDATOR_VERSION, "pymupdf": pymupdf.VersionBind, "evidence": evidence},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False,
    ).encode("utf-8")
    weight = len(serialized)
    if weight > MAX_ENTRY_WEIGHT or weight > MAX_WEIGHT or MAX_ENTRIES < 1:
        return compute()
    key = hashlib.sha256(serialized).hexdigest()
    now = time.monotonic()
    for old_key, proof in list(_proofs.items()):
        if now - proof.created >= TTL_SECONDS:
            _weight -= _proofs.pop(old_key).weight
    proof = _proofs.get(key)
    if proof is not None:
        _proofs.move_to_end(key)
        return proof.value  # type: ignore[return-value]
    value = compute()
    if value is not None and (not isinstance(value, str) or len(value) > 256):
        return value
    while _proofs and (len(_proofs) >= MAX_ENTRIES or _weight + weight > MAX_WEIGHT):
        _old_key, old = _proofs.popitem(last=False)
        _weight -= old.weight
    _proofs[key] = _Proof(time.monotonic(), weight, value)
    _weight += weight
    return value
