"""模型服务商多协议载荷组装、SSE 解析与响应归一化。"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import json
import logging
import ssl
from typing import Literal

import httpcore
import httpx

from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.clients.embedding_validation import is_valid_embedding_vector
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)

_PROVIDER_TEST_INPUT = "1 + 1 = ?"
# 对话补全探测只要求上游能返回非空内容；提示词同时兼容 json_object 响应格式。
_PROVIDER_CHAT_TEST_INPUT = (
    '请只返回 JSON，不要解释。格式：{"ok":true}。'
)
_EXPECTED_EMBEDDING_DIMENSION = EMBEDDING_DIMENSION
# 对话补全探测要留出思维链耗时；推理型模型即使只输出少量 token 也可能需要数十秒。
_CHAT_PROBE_TOTAL_TIMEOUT_SECONDS = 90.0
# 探测只验证「能否返回非空内容」，与业务输出上限无关；推理模型需要足够预算产生可见正文。
_CHAT_PROBE_MAX_OUTPUT_TOKENS = 512
# SSE 响应头到达后，相邻分片间的空闲读上限：避免上游 TCP 假死时把 300~600s 总预算全部空等完。
_SSE_CHUNK_IDLE_TIMEOUT_SECONDS = 90.0
# 模型发现是同步的辅助能力：慢网关的 /models 常要 30 秒以上，20 秒预算会把可用
# 的服务商误判成失败。provider 级连接测试不受这里影响，它仍由 _provider_probe_timeout
# 收敛到前端预算内（见该函数文档字符串）。
_MODELS_TOTAL_TIMEOUT_SECONDS = 60.0
# 聚合网关可能返回上千个模型；界面只需要可选项，超出部分截断并告知调用方。
_MODELS_MAX_ITEMS = 500


@dataclass(frozen=True)
class ProviderConnectionProbe:
    """一次提供方连通性探测结果：状态、耗时、时间与失败原因。"""

    status: Literal["success", "failed"]
    latency_ms: int
    tested_at: datetime
    failure_reason: str | None = None
    request_id: str | None = None
    response_model: str | None = None
    response_dimension: int | None = None


@dataclass(frozen=True)
class ProviderModelInfo:
    """上游模型清单里的一项。"""

    id: str
    owned_by: str | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    supports_chat: bool | None = None
    supports_embeddings: bool | None = None
    supports_images: bool | None = None
    supports_reasoning: bool | None = None
    thinking_levels: tuple[str, ...] | None = None
    default_thinking_level: str | None = None


@dataclass(frozen=True)
class ProviderModelListResult:
    """模型发现结果；失败时只带原因，不抛异常。"""

    status: Literal["success", "failed"]
    latency_ms: int
    fetched_at: datetime
    models: tuple[ProviderModelInfo, ...] = ()
    truncated: bool = False
    failure_reason: str | None = None


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def _api_path(value: object, default: str) -> str:
    return value if isinstance(value, str) and value.startswith("/") else default


def _model_entry_id(entry: object) -> tuple[str | None, str | None]:
    """从一条清单记录里取出模型标识与归属方。

    OpenAI 兼容服务返回 {"id": ..., "owned_by": ...}，部分自建网关用
    name/model 字段，还有的直接给字符串数组，这里统一兼容。
    """

    if isinstance(entry, str):
        normalized = entry.strip()
        return (normalized or None, None)
    if not isinstance(entry, dict):
        return (None, None)
    for key in ("id", "name", "model"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            owner = entry.get("owned_by")
            return (
                value.strip(),
                owner.strip() if isinstance(owner, str) and owner.strip() else None,
            )
    return (None, None)


def _model_info(model_id: str, owner: str | None, entry: object) -> ProviderModelInfo:
    fields = entry if isinstance(entry, dict) else {}
    top = fields.get("top_provider")
    architecture = fields.get("architecture")
    capabilities = fields.get("capabilities")
    image_input = capabilities.get("image_input") if isinstance(capabilities, dict) else None

    def limit(*values: object) -> int | None:
        return next((v for v in values if type(v) is int and 1 <= v <= 1_000_000), None)

    def capability(key: str, inferred: bool | None = None) -> bool | None:
        value = fields.get(key)
        return value if isinstance(value, bool) else inferred

    modalities = architecture.get("input_modalities") if isinstance(architecture, dict) else None
    methods = fields.get("supportedGenerationMethods")
    image_support = image_input.get("supported") if isinstance(image_input, dict) else None
    if not isinstance(image_support, bool):
        image_support = "image" in modalities if isinstance(modalities, list) else None
    valid_levels = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
    raw_levels = fields.get("thinking_levels")
    parsed_levels: tuple[str, ...] | None = None
    if isinstance(raw_levels, list):
        filtered = tuple(dict.fromkeys(item for item in raw_levels if isinstance(item, str) and item in valid_levels))
        if filtered:
            parsed_levels = filtered
    raw_default_level = fields.get("default_thinking_level")
    parsed_default_level = raw_default_level if isinstance(raw_default_level, str) and raw_default_level in valid_levels else None
    return ProviderModelInfo(
        id=model_id,
        owned_by=owner,
        context_window=limit(
            fields.get("context_window"), fields.get("context_length"),
            fields.get("inputTokenLimit"), fields.get("max_input_tokens"),
        ),
        max_output_tokens=limit(
            fields.get("max_output_tokens"), fields.get("outputTokenLimit"), fields.get("max_tokens"),
            top.get("max_completion_tokens") if isinstance(top, dict) else None,
        ),
        supports_chat=capability("supports_chat", "generateContent" in methods if isinstance(methods, list) else None),
        supports_embeddings=capability("supports_embeddings", "embedContent" in methods if isinstance(methods, list) else None),
        supports_images=capability("supports_images", image_support),
        supports_reasoning=capability("supports_reasoning"),
        thinking_levels=parsed_levels,
        default_thinking_level=parsed_default_level,
    )


def _parse_model_list(
    payload: object,
    *,
    max_items: int,
) -> tuple[tuple[ProviderModelInfo, ...], bool]:
    """解析模型清单响应，返回去重后的模型与是否被截断。

    上游数量可能很大，界面只需要能选的标识，因此按 max_items 截断，
    并保留上游顺序（部分网关按推荐度排序）。
    """

    entries: object = None
    if isinstance(payload, dict):
        for key in ("data", "models"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                entries = candidate
                break
    elif isinstance(payload, list):
        entries = payload
    if not isinstance(entries, list):
        return ((), False)
    seen: set[str] = set()
    models: list[ProviderModelInfo] = []
    truncated = False
    for entry in entries:
        model_id, owned_by = _model_entry_id(entry)
        if model_id is None or model_id in seen:
            continue
        if len(models) >= max_items:
            truncated = True
            break
        seen.add(model_id)
        models.append(_model_info(model_id, owned_by, entry))
    return (tuple(models), truncated)


_MODEL_LIST_VALUE_FAILURE_REASONS = frozenset(
    {
        "redirect_not_allowed",
        "response_too_large",
        "unauthorized",
        "models_endpoint_not_found",
    }
)


def _exception_chain(error: BaseException) -> tuple[BaseException, ...]:
    """遍历异常因果链，不读取或记录异常文本，避免泄露请求中的敏感数据。"""

    pending = [error]
    seen: set[int] = set()
    chain: list[BaseException] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        chain.append(current)
        for nested in (current.__cause__, current.__context__, *current.args):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return tuple(chain)


def _model_list_failure(error: Exception) -> tuple[str, int | None]:
    """将模型发现异常压缩为可公开的稳定分类，绝不传递上游错误正文。"""

    chain = _exception_chain(error)
    if any(isinstance(item, (TimeoutError, httpx.TimeoutException)) for item in chain):
        return ("timeout", None)
    if any(isinstance(item, BusinessError) for item in chain):
        return ("provider_validation_failed", None)
    if isinstance(error, ValueError):
        reason = str(error)
        if reason in _MODEL_LIST_VALUE_FAILURE_REASONS:
            return (reason, None)
        return ("invalid_model_list_response", None)
    status_error = next(
        (item for item in chain if isinstance(item, httpx.HTTPStatusError)),
        None,
    )
    if status_error is not None:
        return ("upstream_http_error", status_error.response.status_code)
    if any(isinstance(item, ssl.SSLError) for item in chain):
        return ("tls_error", None)
    if any(
        isinstance(
            item,
            (
                httpx.TransportError,
                httpcore.NetworkError,
                httpcore.ProtocolError,
                OSError,
            ),
        )
        for item in chain
    ):
        return ("connection_error", None)
    return ("request_failed", None)


def _log_model_list_failure(
    error: Exception,
    *,
    failure_reason: str,
    status_code: int | None,
) -> None:
    """记录可排障的安全摘要；不得使用 exc_info 或异常消息。"""

    if status_code is None:
        logger.info(
            "Model provider model discovery failed: reason=%s exception_type=%s",
            failure_reason,
            type(error).__name__,
        )
        return
    logger.info(
        "Model provider model discovery failed: reason=%s exception_type=%s status_code=%s",
        failure_reason,
        type(error).__name__,
        status_code,
    )


def _provider_headers(
    api_style: str,
    api_key: str,
    custom_headers: dict[str, str] | None,
) -> dict[str, str]:
    headers = {"Content-Type": "application/json", **(custom_headers or {})}
    if api_style == "anthropic_messages":
        if api_key:
            headers["x-api-key"] = api_key
        headers.setdefault("anthropic-version", "2023-06-01")
    elif api_style != "google_generative_ai" and api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _models_path(api_style: str, api_key: str) -> str:
    if api_style == "google_generative_ai":
        return f"/models?key={api_key}"
    return "/models"


def _chat_path(api_style: str, model: str, api_key: str) -> str:
    if api_style == "responses":
        return "/responses"
    if api_style == "anthropic_messages":
        return "/messages"
    if api_style == "google_generative_ai":
        clean_model = model.removeprefix("models/")
        return f"/models/{clean_model}:generateContent?key={api_key}"
    return "/chat/completions"


NATIVE_SCHEMA_API_STYLES = frozenset({"chat_completions", "responses"})


@dataclass(frozen=True)
class StrictJsonSchema:
    name: str
    schema: dict

    def format_fields(self, api_style: str) -> dict:
        spec = {"name": self.name, "strict": True, "schema": self.schema}
        if api_style == "responses":
            return {"text": {"format": {"type": "json_schema", **spec}}}
        if api_style == "chat_completions":
            return {"response_format": {"type": "json_schema", "json_schema": spec}}
        raise ValueError("unsupported_json_schema_api_style")


def _chat_payload(
    api_style: str,
    model: str,
    messages: list[dict[str, object]],
    temperature: float,
    top_p: float,
    max_output_tokens: int,
    response_format: str,
) -> dict[str, object]:
    if any(not isinstance(message.get("content"), str) for message in messages):
        return _multimodal_chat_payload(
            api_style,
            model,
            messages,
            temperature,
            top_p,
            max_output_tokens,
            response_format,
        )
    if api_style == "responses":
        payload: dict[str, object] = {
            "model": model,
            "input": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_output_tokens": max_output_tokens,
        }
        if response_format == "json_object":
            payload["text"] = {"format": {"type": "json_object"}}
        return payload
    if api_style == "anthropic_messages":
        return {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_output_tokens,
        }
    if api_style == "google_generative_ai":
        return {
            "contents": [
                {
                    "role": "model" if message["role"] == "assistant" else "user",
                    "parts": [{"text": message["content"]}],
                }
                for message in messages
            ],
            "generationConfig": {
                "temperature": temperature,
                "topP": top_p,
                "maxOutputTokens": max_output_tokens,
                **({"responseMimeType": "application/json"} if response_format == "json_object" else {}),
            },
        }
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_output_tokens,
        "stream": False,
    }
    if response_format == "json_object":
        payload["response_format"] = {"type": "json_object"}
    return payload


_ENABLE_THINKING_OFF_HOST_SUFFIXES = (
    "siliconflow.cn",
    "siliconflow.com",
    "dashscope.aliyuncs.com",
    "deepseek.com",
)
_REGIONAL_STREAMING_HOST_SUFFIXES = (
    "dashscope-intl.aliyuncs.com",
    "dashscope-us.aliyuncs.com",
    "maas.aliyuncs.com",
)


def _gemini_model_forbids_zero_thinking(model: str | None) -> bool:
    name = (model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return name.startswith("gemini-2.5-pro") or name.startswith("gemini-3-pro")


def _host_matches_suffixes(hostname: str | None, suffixes: tuple[str, ...]) -> bool:
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in suffixes)


def _supports_enable_thinking_toggle(hostname: str | None) -> bool:
    return _host_matches_suffixes(hostname, _ENABLE_THINKING_OFF_HOST_SUFFIXES)


def _apply_thinking_level(
    payload,
    api_style,
    level,
    *,
    hostname: str | None = None,
    supports_reasoning: bool = False,
    explicit_override: bool = False,
    model: str | None = None,
):
    """按连接协议发送有效思考级别（用途显式覆盖优先，否则沿用模型默认）。"""
    if not level:
        return
    if level == "off":
        if api_style == "google_generative_ai":
            if _gemini_model_forbids_zero_thinking(model):
                if explicit_override:
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR,
                        f"模型 {model} 不支持显式关闭思考（off），请调整用途或模型思考强度配置",
                    )
                return
            # 支持关闭思考的 Gemini 型号（如 Gemini 2.5 Flash）在开启推理或显式覆盖为 off 时下发 thinkingBudget=0。
            if supports_reasoning or explicit_override:
                payload.setdefault("generationConfig", {})["thinkingConfig"] = {"thinkingBudget": 0}
            return
        if api_style not in {"responses", "anthropic_messages"}:
            if _supports_enable_thinking_toggle(hostname):
                payload["enable_thinking"] = False
            elif supports_reasoning:
                # 本地/OpenAI 兼容推理代理（如 workbuddy）用 reasoning_effort="none" 关闭默认思考。
                payload["reasoning_effort"] = "none"
        return
    if api_style == "responses":
        payload["reasoning"] = {"effort": level}
    elif api_style == "anthropic_messages":
        payload["thinking"] = {"type": "adaptive"}
        payload["output_config"] = {"effort": {"minimal": "low", "xhigh": "high"}.get(level, level)}
    elif api_style == "google_generative_ai":
        payload["generationConfig"]["thinkingConfig"] = {"thinkingLevel": level}
    else:
        payload["reasoning_effort"] = level


def _should_stream_chat(api_style: str, target, *, supports_reasoning: bool) -> bool:
    """仅对已确认支持 OpenAI SSE 与 stream_options 的端点启用流式，且与思考开关参数解耦。"""
    if api_style != "chat_completions":
        return False
    hostname = getattr(target, "hostname", None)
    if _supports_enable_thinking_toggle(hostname) or _host_matches_suffixes(
        hostname, _REGIONAL_STREAMING_HOST_SUFFIXES
    ):
        return True
    host = (hostname or "").strip().lower().rstrip(".")
    return host in {"127.0.0.1", "localhost", "::1"} and supports_reasoning


def _parse_chat_sse_stream(raw_bytes: bytes, fallback_model: str, *, single_choice: bool = False) -> dict[str, object]:
    """将 OpenAI 兼容 SSE 流聚合为标准 chat.completion 响应对象，拦截流内错误并校验结束信号。"""
    text = raw_bytes.decode("utf-8")
    response_id: str | None = None
    model_name: str = fallback_model
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason: str | None = None
    usage: dict[str, object] | None = None
    refused = False
    invalid_choice = False
    saw_event = False
    saw_done = False
    current_event_name: str | None = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            current_event_name = None
            continue
        if stripped.startswith(":"):
            continue
        if stripped.startswith("event:"):
            current_event_name = stripped[6:].strip().lower()
            continue
        if not stripped.startswith("data:"):
            continue
        data = stripped[5:].strip()
        if not data:
            continue
        if data == "[DONE]":
            saw_done = True
            break
        if current_event_name == "error":
            raise ValueError("sse_stream_error")
        event = json.loads(data)
        if not isinstance(event, dict):
            continue
        if (
            event.get("error") is not None
            or event.get("type") == "error"
            or event.get("status") in {"failed", "incomplete"}
        ):
            raise ValueError("sse_stream_error")
        saw_event = True
        if isinstance(event.get("id"), str) and not response_id:
            response_id = event["id"]
        if isinstance(event.get("model"), str) and event["model"]:
            model_name = event["model"]
        if isinstance(event.get("usage"), dict) and event["usage"]:
            usage = event["usage"]
        choices = event.get("choices")
        # 空 choices 是合法的独立用量帧；严格审核不能把不同 index 的正文拼到一起。
        if single_choice and choices != [] and (
            not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict)
            or choices[0].get("index", 0) != 0 or finish_reason is not None
        ):
            invalid_choice = True
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            first = choices[0]
            if isinstance(first.get("finish_reason"), str) and first["finish_reason"]:
                finish_reason = first["finish_reason"]
            delta = first.get("delta")
            if any(isinstance(part, dict) and part.get("refusal") for part in (delta, first.get("message"))):
                refused = True
            if isinstance(delta, dict):
                piece = delta.get("content")
                if isinstance(piece, str):
                    content_parts.append(piece)
                reasoning = delta.get("reasoning_content")
                if isinstance(reasoning, str):
                    reasoning_parts.append(reasoning)
            message = first.get("message")
            if isinstance(message, dict) and not content_parts:
                piece = message.get("content")
                if isinstance(piece, str):
                    content_parts.append(piece)

    if not saw_event:
        raise ValueError("invalid_json_response")
    if not saw_done and finish_reason is None:
        raise ValueError("incomplete_sse_stream")
    message_obj: dict[str, object] = {"role": "assistant", "content": "".join(content_parts)}
    if refused:
        message_obj["refusal"] = True
    if reasoning_parts:
        message_obj["reasoning_content"] = "".join(reasoning_parts)
    choice: dict[str, object] = {"index": 0, "message": message_obj}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    result: dict[str, object] = {"model": model_name, "choices": [] if invalid_choice else [choice]}
    if response_id is not None:
        result["id"] = response_id
    if usage is not None:
        result["usage"] = usage
    return result


def _multimodal_chat_payload(
    api_style: str,
    model: str,
    messages: list[dict[str, object]],
    temperature: float,
    top_p: float,
    max_output_tokens: int,
    response_format: str,
) -> dict[str, object]:
    """把文本加图片消息转换成当前服务商的请求体。字符串消息仍走原路径。"""

    styled = [_style_multimodal_message(api_style, message) for message in messages]
    if api_style == "google_generative_ai":
        config: dict[str, object] = {
            "temperature": temperature,
            "topP": top_p,
            "maxOutputTokens": max_output_tokens,
        }
        if response_format == "json_object":
            config["responseMimeType"] = "application/json"
        return {
            "contents": [
                {
                    "role": "model" if item["role"] == "assistant" else "user",
                    "parts": item["parts"],
                }
                for item in styled
            ],
            "generationConfig": config,
        }
    if api_style == "responses":
        payload: dict[str, object] = {
            "model": model,
            "input": styled,
            "temperature": temperature,
            "top_p": top_p,
            "max_output_tokens": max_output_tokens,
        }
        if response_format == "json_object":
            payload["text"] = {"format": {"type": "json_object"}}
        return payload
    if api_style == "anthropic_messages":
        return {
            "model": model,
            "messages": styled,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_output_tokens,
        }
    payload = {
        "model": model,
        "messages": styled,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_output_tokens,
        "stream": False,
    }
    if response_format == "json_object":
        payload["response_format"] = {"type": "json_object"}
    return payload


def _style_multimodal_message(api_style: str, message: dict[str, object]) -> dict[str, object]:
    role = str(message.get("role") or "user")
    content = message.get("content")
    parts = content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]
    if api_style == "google_generative_ai":
        return {"role": role, "parts": [_google_part(part) for part in parts]}
    if api_style == "anthropic_messages":
        return {"role": role, "content": [_anthropic_part(part) for part in parts]}
    if api_style == "responses":
        return {"role": role, "content": [_responses_part(part) for part in parts]}
    return {"role": role, "content": parts}


def _image_data_url(part: object) -> tuple[str, str]:
    if not isinstance(part, dict):
        raise ValueError("invalid_image_content")
    image = part.get("image_url")
    url = image.get("url") if isinstance(image, dict) else None
    if not isinstance(url, str) or not url.startswith("data:") or "," not in url:
        raise ValueError("invalid_image_content")
    header, data = url.split(",", 1)
    mime = header[5:].split(";", 1)[0]
    if mime not in {"image/png", "image/jpeg", "image/webp"} or len(data) > 8 * 1024 * 1024:
        raise ValueError("invalid_image_content")
    return mime, data


def _google_part(part: object) -> dict[str, object]:
    if isinstance(part, dict) and part.get("type") == "text":
        return {"text": str(part.get("text") or "")}
    mime, data = _image_data_url(part)
    return {"inline_data": {"mime_type": mime, "data": data}}


def _anthropic_part(part: object) -> dict[str, object]:
    if isinstance(part, dict) and part.get("type") == "text":
        return {"type": "text", "text": str(part.get("text") or "")}
    mime, data = _image_data_url(part)
    return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}


def _responses_part(part: object) -> dict[str, object]:
    if isinstance(part, dict) and part.get("type") == "text":
        return {"type": "input_text", "text": str(part.get("text") or "")}
    _mime, data_url = _image_data_url(part)
    image = part.get("image_url") if isinstance(part, dict) else None
    url = image.get("url") if isinstance(image, dict) else ""
    del data_url
    return {"type": "input_image", "image_url": url}


def _responses_incomplete_reason(payload: dict, finish: str) -> str:
    """incomplete 时优先采用供应商给出的具体原因（如 content_filter、max_output_tokens），下游才能区分拦截与截断。"""
    details = payload.get("incomplete_details")
    reason = details.get("reason") if isinstance(details, dict) else None
    return reason if finish == "incomplete" and isinstance(reason, str) and reason else finish


def _strict_responses_choice(payload: dict) -> dict:
    """只从最终助手消息取审核正文；保留失败标志，供用量记账后的审核入口裁决。"""
    finish = payload.get("status") or "completed"
    summary = payload.get("output_text")
    content = summary if isinstance(summary, str) else None
    refused = False
    if "output" in payload:
        output = payload["output"]
        messages = [
            item for item in output if isinstance(item, dict)
            and item.get("type") == "message" and item.get("role") == "assistant"
            and item.get("phase") in (None, "final_answer")
        ] if isinstance(output, list) else []
        content = None
        if len(messages) == 1:
            message = messages[0]
            if finish == "completed":
                finish = message.get("status") or "completed"
            parts = message.get("content")
            if isinstance(parts, list):
                refused = any(isinstance(part, dict) and part.get("type") == "refusal" for part in parts)
                if all(isinstance(part, dict) and part.get("type") == "output_text"
                       and isinstance(part.get("text"), str) for part in parts):
                    content = "".join(part["text"] for part in parts)
    if payload.get("error") is not None:
        finish = "failed"
    elif payload.get("incomplete_details") is not None and finish == "completed":
        finish = "incomplete"
    finish = _responses_incomplete_reason(payload, finish)
    return {"finish_reason": "stop" if finish == "completed" else finish,
            "message": {"role": "assistant", "content": content, "refusal": refused}}


def _normalize_chat_payload(payload: object, api_style: str, model: str, *, strict_schema: bool = False) -> object:
    if not isinstance(payload, dict) or api_style == "chat_completions":
        return payload
    if strict_schema and api_style == "responses":
        return {"id": payload.get("id"), "model": payload.get("model") or model,
                "choices": [_strict_responses_choice(payload)], "usage": payload.get("usage")}
    content = ""
    if api_style == "responses":
        content = str(payload.get("output_text") or "")
        if not content:
            output = payload.get("output")
            if isinstance(output, list):
                for item in output:
                    if isinstance(item, dict) and isinstance(item.get("content"), list):
                        for part in item["content"]:
                            if isinstance(part, dict) and isinstance(part.get("text"), str):
                                content += part["text"]
    elif api_style == "anthropic_messages":
        parts = payload.get("content")
        if isinstance(parts, list):
            content = "".join(
                str(part.get("text") or "") for part in parts if isinstance(part, dict)
            )
    else:
        candidates = payload.get("candidates")
        if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
            candidate_content = candidates[0].get("content")
            if isinstance(candidate_content, dict) and isinstance(candidate_content.get("parts"), list):
                content = "".join(
                    str(part.get("text") or "")
                    for part in candidate_content["parts"]
                    if isinstance(part, dict)
                )
    # 不丢弃供应商的截断/失败标志：严格识别调用方不能将截断 JSON 当作成功。
    if api_style == "responses":
        finish_reason = ("stop" if payload.get("status") in (None, "completed")
                         else _responses_incomplete_reason(payload, str(payload["status"])))
    elif api_style == "anthropic_messages":
        reason = payload.get("stop_reason")
        finish_reason = "stop" if reason in (None, "end_turn", "stop_sequence") else str(reason)
    else:
        candidates = payload.get("candidates") or []
        reason = candidates[0].get("finishReason") if candidates and isinstance(candidates[0], dict) else None
        finish_reason = "stop" if reason in (None, "STOP") else str(reason)
    return {
        "id": payload.get("id"),
        "model": payload.get("model") or payload.get("modelVersion") or model,
        "choices": [{"finish_reason": finish_reason, "message": {"role": "assistant", "content": content}}],
        "usage": payload.get("usage") or payload.get("usageMetadata"),
    }


def _messages_contain_images(messages: Sequence[dict[str, object]]) -> bool:
    """检查对话消息里是否包含任意图片块，防止多模态请求降级到纯文本备用模型。"""
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if (
                part_type in {"image_url", "image", "input_image"}
                or "image_url" in part
                or "inline_data" in part
            ):
                return True
    return False


def _embedding_dimension(payload: object) -> int | None:
    """返回响应中第一条向量的实际维度；结构不符合时返回 None。

    与 _embedding_is_valid 分离，是为了在维度不匹配时仍能把真实维度回报给调用方，
    而不是只给出一个布尔结论。
    """

    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    embedding = data[0].get("embedding")
    if not isinstance(embedding, list):
        return None
    return len(embedding)


def _embedding_is_valid(payload: object, *, expected_dimension: int, expected_count: int = 1) -> bool:
    if not isinstance(payload, dict):
        return False
    data = payload.get("data")
    if not isinstance(data, list) or not data or len(data) != expected_count:
        return False
    return all(
        isinstance(item, dict)
        and item.get("index", index) == index
        and is_valid_embedding_vector(item.get("embedding"), dimension=expected_dimension)
        for index, item in enumerate(data)
    )


def _chat_reply_is_valid(payload: object) -> bool:
    """对话补全探测只要求返回非空文本内容，不解析业务结构。"""

    if not isinstance(payload, dict):
        return False
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return False
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            isinstance(item, dict) and str(item.get("text") or "").strip()
            for item in content
        )
    return False
