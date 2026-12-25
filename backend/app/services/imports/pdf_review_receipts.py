"""PDF 审核回执：保留已验证的调用身份；不从未知送达状态盲目补发。"""
from __future__ import annotations

from uuid import UUID, uuid5

from app.clients.split_constants import SECONDARY_REVIEW_PURPOSE


def can_retry_primary(entry: dict) -> bool:
    """恢复只允许有『未发出/限流』证据的退避，或已收到确定错误结果的同轮纠错。"""
    attempts = entry.get("_attempts")
    if (not isinstance(attempts, list) or not attempts or len(attempts) != entry.get("model_calls")
            or entry.get("secondary_review_calls")):
        return False
    return all(
        isinstance(attempt, dict) and attempt.get("number") == number
        and not attempt.get("phase") and attempt.get("status") == "failed"
        and ((attempt.get("retry_action") == "backoff" and attempt.get("transport") in {"T1", "T2", "T3"}
              and attempt.get("code") in {"ai_review_timeout", "ai_review_call_failed"})
             or (attempt.get("retry_action") == "correct" and attempt.get("code") == "ai_review_invalid_response"))
        for number, attempt in enumerate(attempts, 1)
    )


def secondary_receipt(record: dict, binding: dict) -> str:
    from app.services.imports.ai_review_contract import canonical_hash

    # 逻辑调用号用于关联真实用量；完整绑定（含版本和参数）只进入摘要，不透出凭据。
    return canonical_hash({
        "candidate": record["candidate_id"], "input": record["input_fingerprint"],
        "secondary_model": binding, "model_calls": record["model_calls"],
        "logical_id": str(uuid5(UUID(record["logical_call_id"]), SECONDARY_REVIEW_PURPOSE)),
        "attempts": record["_attempts"], "verification": record["post_repair_verification"],
    })


def matches_secondary_receipt(record: dict, binding: dict, *, required: bool) -> bool:
    if (not binding or binding.get("binding_id") == record["model"].get("binding_id")
            or record["post_repair_verification"].get("model_name") != binding["model_name"]):
        return False
    attempts = record["_attempts"]
    if not attempts or attempts[-1].get("phase") != "verify" or attempts[-1].get("status") != "received":
        return False
    if attempts[0].get("reused") is True:
        # 沿用初审回执有两个来源：显式单题恢复，以及阶段重试（此时 _primary_operation_id 为空值）。
        if (not (record.get("_recovery_operation_id") or "_primary_operation_id" in record)
                or attempts[0].get("phase") or attempts[0].get("status") != "received" or not record.get("_history")
                or not any({**old, "reused": True} == attempts[0]
                           for old in record["_history"][-1].get("_attempts", []))):
            return False
        attempts = attempts[1:]
    if (type(record.get("model_calls")) is not int or record["model_calls"] != len(attempts)
            or any(a.get("reused") or type(a.get("number")) is not int or a["number"] != i
                   for i, a in enumerate(attempts, 1))):
        return False
    return ((not required and "_secondary_receipt" not in record)
            or record.get("_secondary_receipt") == secondary_receipt(record, binding))
