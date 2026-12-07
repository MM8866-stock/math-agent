"""模型用量解析、费用换算与调用明细写入。

只保存整数计数与金额，绝不保存提示词、模型回复、密钥或 usage 原始 JSON。
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import null, select
from sqlalchemy.orm import Session

from app.clients.split_constants import METADATA_PURPOSES, REVIEW_PURPOSE
from app.database import SyncSessionLocal
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider_model import ModelProviderModel
from app.utils.tracing import get_trace_id, normalize_trace_id

logger = logging.getLogger(__name__)

MICROS_PER_YUAN = 1_000_000
MAX_PRICE_MICROS = 1_000_000_000  # 1000 元 / 百万 token
PRODUCTION_CHAT_OPERATION = "production_chat"
PRODUCTION_PURPOSES = (
    "question_split",
    "question_layout",
    "question_extract_vision",
    "question_extract_text",
    "question_recognize_independent",
    "question_recognition_compare",
    "question_recognition_recheck",
    *METADATA_PURPOSES,
    REVIEW_PURPOSE,
    "question_enrichment",
    "question_retrieval_embedding",
)
_PRICE_PATTERN = re.compile(r"\d{1,4}(?:\.\d{1,6})?\Z")
_SAFE_IDENTIFIER = re.compile(r"[a-z][a-z0-9_:-]{0,63}\Z")
_MAX_DURATION_MS = 86_400_000


@dataclass(frozen=True)
class UsageCounts:
    """一次上游响应里的用量：输入、输出与总数，缺失一律为空。"""

    input: int | None = None
    output: int | None = None
    total: int | None = None


@dataclass(frozen=True)
class ChatUsageContext:
    """一次生产对话调用的用量上下文：只有标识，没有提示词、回复或密钥。

    同一次逻辑调用的多次重试共享同一个 `logical_call_id`，尝试序号由查询时按
    `created_at` 计算。
    """

    purpose: str
    provider_id: uuid.UUID | None = None
    binding_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    task_id: uuid.UUID | None = None
    logical_call_id: uuid.UUID = field(default_factory=uuid.uuid4)
    trace_id: str | None = field(default_factory=get_trace_id)

    def __post_init__(self) -> None:
        object.__setattr__(self, "trace_id", normalize_trace_id(self.trace_id))
        if self.purpose not in PRODUCTION_PURPOSES:
            raise ValueError("chat usage purpose is invalid")
        if not isinstance(self.logical_call_id, uuid.UUID):
            raise ValueError("chat usage logical_call_id must be a UUID")
        for name in ("provider_id", "binding_id", "revision_id", "task_id"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, uuid.UUID):
                raise ValueError(f"chat usage {name} must be a UUID")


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


def _current_prices(
    db: Session, provider_id: uuid.UUID | None, model: str
) -> tuple[int | None, int | None]:
    """读取该服务商与模型当前的输入/输出单价；没有条目或未定价时返回空。"""

    if provider_id is None:
        return (None, None)
    row = db.execute(
        select(
            ModelProviderModel.input_price_per_mtok_micros,
            ModelProviderModel.output_price_per_mtok_micros,
        ).where(
            ModelProviderModel.provider_id == provider_id,
            ModelProviderModel.model_id == model,
        )
    ).first()
    if row is None:
        return (None, None)
    return (row[0], row[1])


def _write_chat_attempt(
    context: ChatUsageContext,
    *,
    model: str,
    status: str,
    duration_ms: int,
    counts: UsageCounts,
    fallback_reason: str | None = None,
) -> None:
    """在独立短事务里写一行调用明细，不进入导入任务的事务。"""

    if not isinstance(context, ChatUsageContext):
        raise ValueError("chat usage context is invalid")
    if not isinstance(counts, UsageCounts):
        raise ValueError("chat usage counts are invalid")
    if (
        not isinstance(model, str)
        or not model.strip()
        or len(model) > 256
        or any(not character.isprintable() for character in model)
    ):
        raise ValueError("chat usage model is invalid")
    if _SAFE_IDENTIFIER.fullmatch(status) is None:
        raise ValueError("chat usage status is invalid")
    if fallback_reason is not None and (
        not isinstance(fallback_reason, str)
        or _SAFE_IDENTIFIER.fullmatch(fallback_reason) is None
    ):
        raise ValueError("chat usage fallback_reason is invalid")
    if isinstance(duration_ms, bool) or not isinstance(duration_ms, int):
        raise ValueError("chat usage duration is invalid")
    duration = min(_MAX_DURATION_MS, max(0, duration_ms))
    with SyncSessionLocal() as db:
        input_price, output_price = _current_prices(db, context.provider_id, model)
        db.add(
            ModelCallAttempt(
                attempt_id=uuid.uuid4(),
                logical_call_id=context.logical_call_id,
                # ORM None may trigger the column default at flush. A captured
                # absence must remain SQL NULL rather than borrow a later trace.
                trace_id=context.trace_id if context.trace_id is not None else null(),
                purpose=context.purpose,
                binding_id=context.binding_id,
                revision_id=context.revision_id,
                model=model,
                operation=PRODUCTION_CHAT_OPERATION,
                status=status,
                duration_ms=duration,
                input_tokens=counts.input,
                output_tokens=counts.output,
                token_usage=counts.total,
                usage_estimated=counts.total is None,
                cost_micros=compute_cost_micros(
                    counts.input, counts.output, input_price, output_price
                ),
                fallback_reason=fallback_reason,
                provider_id=context.provider_id,
                task_id=context.task_id,
            )
        )
        db.commit()


def record_chat_attempt(
    context: ChatUsageContext,
    *,
    model: str,
    status: str,
    duration_ms: int,
    counts: UsageCounts | None = None,
    fallback_reason: str | None = None,
) -> None:
    """记录一次真实 HTTP 尝试；任何失败只记一条不含正文的 warning。

    统计是辅助信息：这里绝不外抛，避免因为写指标失败而让导入任务失败。
    """

    try:
        _write_chat_attempt(
            context,
            model=model,
            status=status,
            duration_ms=duration_ms,
            counts=counts if counts is not None else UsageCounts(),
            fallback_reason=fallback_reason,
        )
    except Exception as exc:
        logger.warning("model usage record failed: %s", type(exc).__name__)


async def record_chat_attempt_async(
    context: ChatUsageContext | None,
    *,
    model: str,
    status: str,
    duration_ms: int,
    counts: UsageCounts | None = None,
    fallback_reason: str | None = None,
) -> None:
    """在事件循环里把写入放到线程执行，避免阻塞；失败同样只记 warning。"""

    if context is None:
        return
    try:
        await asyncio.to_thread(
            record_chat_attempt,
            context,
            model=model,
            status=status,
            duration_ms=duration_ms,
            counts=counts,
            fallback_reason=fallback_reason,
        )
    except Exception as exc:
        logger.warning("model usage record failed: %s", type(exc).__name__)


def format_price(micros: int | None) -> str | None:
    """把微元金额转成十进制人民币字符串：至少 4 位小数，最多 6 位。"""

    if micros is None:
        return None
    whole, _, fraction = format(Decimal(micros) / MICROS_PER_YUAN, "f").partition(".")
    if len(fraction) < 4:
        return f"{whole}.{(fraction + '0000')[:4]}"
    return f"{whole}.{fraction}"
