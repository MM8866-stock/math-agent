"""模型用量解析与费用换算（纯函数，不含正文、密钥或原始 usage JSON）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal

MICROS_PER_YUAN = 1_000_000
MAX_PRICE_MICROS = 1_000_000_000  # 1000 元 / 百万 token
_PRICE_PATTERN = re.compile(r"\d{1,4}(?:\.\d{1,6})?\Z")


@dataclass(frozen=True)
class UsageCounts:
    """一次上游响应里的用量：输入、输出与总数，缺失一律为空。"""

    input: int | None = None
    output: int | None = None
    total: int | None = None


def _count(value: object) -> int | None:
    """只接受非负整数；bool、浮点、字符串、负数一律视为缺失。"""

    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 else None


def parse_usage(payload: object, api_style: str) -> UsageCounts:
    """按协议从归一化后的对话响应里取输入/输出/总数。

    字段缺失、非整数或负数都记为空，绝不按字符数估算；只有总数时拆分留空，
    只有输入与输出时补出总数。`_normalize_chat_payload` 已把非 chat 协议的
    usage 原样放进 `usage` 键，所以这里按 `api_style` 选字段名。
    """

    if not isinstance(payload, dict):
        return UsageCounts()
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return UsageCounts()
    if api_style == "google_generative_ai":
        input_tokens = _count(usage.get("promptTokenCount"))
        output_tokens = _count(usage.get("candidatesTokenCount"))
        total = _count(usage.get("totalTokenCount"))
    elif api_style in {"responses", "anthropic_messages"}:
        input_tokens = _count(usage.get("input_tokens"))
        output_tokens = _count(usage.get("output_tokens"))
        total = None
    else:
        input_tokens = _count(usage.get("prompt_tokens"))
        output_tokens = _count(usage.get("completion_tokens"))
        total = _count(usage.get("total_tokens"))
    if total is None and input_tokens is not None and output_tokens is not None:
        total = input_tokens + output_tokens
    return UsageCounts(input=input_tokens, output=output_tokens, total=total)


def compute_cost_micros(
    input_tokens: int | None,
    output_tokens: int | None,
    input_price_micros: int | None,
    output_price_micros: int | None,
) -> int | None:
    """按输入/输出单价算费用，单位百万分之一元，向上取整。

    任一输入缺失、模型未定价或取值非法时返回 `None`，不猜测费用。
    """

    values = (input_tokens, output_tokens, input_price_micros, output_price_micros)
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in values
    ):
        return None
    total_micros = (
        input_tokens * input_price_micros + output_tokens * output_price_micros
    )
    return -(-total_micros // MICROS_PER_YUAN)


def parse_price(text: str | None) -> int | None:
    """把十进制人民币单价字符串转成微元；`None` 表示未定价。

    只接受最多 4 位整数、最多 6 位小数的非负十进制，范围 0–1000 元；
    其他输入抛 `ValueError`。
    """

    if text is None:
        return None
    if not isinstance(text, str):
        raise ValueError("price must be a decimal string")
    normalized = text.strip()
    if not normalized or _PRICE_PATTERN.fullmatch(normalized) is None:
        raise ValueError("price is invalid")
    micros = int(Decimal(normalized) * MICROS_PER_YUAN)
    if not 0 <= micros <= MAX_PRICE_MICROS:
        raise ValueError("price is out of range")
    return micros
