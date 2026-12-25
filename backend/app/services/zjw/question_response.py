"""组卷网单题模型响应解码；诊断不保留正文、思考内容或任意上游字符串。"""
from __future__ import annotations

import hashlib
import json

from app.services.imports.stages.prepare_pdf import ImportStageError


CONTENT_FILTERED_MESSAGE = "识别模型的内容安全过滤拦截了本题输出；同一模型重试结果相同，请换用其他识别模型重解析或人工补录"


class QuestionResponseError(ImportStageError):
    def __init__(self, reason: str, diagnostics: dict, *, retryable: bool = True):
        if reason == "invalid_envelope":
            code, message, retryable = "ZJW_QUESTION_PROTOCOL_INVALID", "单题识别上游响应协议无效，已停止自动调用", False
        elif reason == "truncated":
            code, message = "ZJW_QUESTION_RESPONSE_TRUNCATED", "单题视觉识别响应未完整返回"
        elif reason == "content_filtered":
            code, message = "ZJW_QUESTION_CONTENT_FILTERED", CONTENT_FILTERED_MESSAGE
        else:
            code, message = "ZJW_QUESTION_RESPONSE_INVALID", "单题视觉识别响应格式无效"
        super().__init__(code, message, retryable=retryable)
        self.diagnostics = {"schema": "zjw-question-response-v1", "reason": reason, **diagnostics}


class _DuplicateKey(ValueError):
    pass


def _reject_constant(value):
    raise ValueError("non_finite_json")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey
        result[key] = value
    return result


def _checked_object(content: dict, details: dict) -> dict:
    try:
        json.dumps(content, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (ValueError, TypeError, RecursionError):
        raise QuestionResponseError("invalid_json", details) from None
    return content


_STOP_FINISH_REASONS = frozenset({"stop", "end_turn", "stop_sequence", "completed"})
_LENGTH_FINISH_REASONS = frozenset({"length", "max_tokens", "max_output_tokens"})
_FILTER_FINISH_REASONS = frozenset({"content_filter", "safety", "recitation"})
_TOOL_FINISH_REASONS = frozenset({"tool_calls", "function_call"})


def normalize_finish_reason(raw_finish: object) -> object:
    """将各兼容模型网关常见的等价 finish_reason 归一到标准枚举，不修改非字符串值。"""
    if not isinstance(raw_finish, str):
        return raw_finish
    lowered = raw_finish.strip().lower()
    if lowered in _STOP_FINISH_REASONS:
        return "stop"
    if lowered in _LENGTH_FINISH_REASONS:
        return "length"
    if lowered in _FILTER_FINISH_REASONS:
        return "content_filter"
    if lowered in _TOOL_FINISH_REASONS:
        return "tool_calls"
    return raw_finish


def parse_question_response(payload: object) -> dict:
    """只接受唯一JSON对象；不修复转义、不拼接模型输出，不从reasoning猜内容。"""
    details = {}
    if not isinstance(payload, dict) or payload.get("error") is not None or payload.get("status") == "failed":
        raise QuestionResponseError("invalid_envelope", details)
    choices = payload.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise QuestionResponseError("invalid_envelope", details)
    choice = choices[0]
    message = choice.get("message")
    if not isinstance(message, dict) or "content" not in message or message.get("role") not in (None, "assistant"):
        raise QuestionResponseError("invalid_envelope", details)
    finish = normalize_finish_reason(choice.get("finish_reason"))
    details["finish_reason"] = finish if finish in (None, "stop", "length", "content_filter", "tool_calls") else "other"
    if finish == "length" or payload.get("status") == "incomplete":
        raise QuestionResponseError("truncated", details, retryable=False)
    if finish == "content_filter":
        raise QuestionResponseError("content_filtered", details, retryable=False)
    if finish not in (None, "stop"):
        raise QuestionResponseError("unfinished_response", details, retryable=False)
    content = message["content"]
    if isinstance(content, dict):
        return _checked_object(content, details)
    if not isinstance(content, str):
        raise QuestionResponseError("invalid_content_type", details)
    details.update(content_length=len(content), content_sha256=hashlib.sha256(content.encode("utf-8", "surrogatepass")).hexdigest())
    text = content.strip()
    if not text:
        raise QuestionResponseError("empty_content", details)
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    candidates = [("normalized_content", text.strip())]
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start and text[start:end + 1] != text.strip():
        candidates.append(("object_slice", text[start:end + 1]))
    for origin, candidate in candidates:
        try:
            result = json.loads(candidate, object_pairs_hook=_unique_object, parse_constant=_reject_constant)
        except _DuplicateKey:
            raise QuestionResponseError("duplicate_json_key", details) from None
        except json.JSONDecodeError as exc:
            lowered_msg = exc.msg.lower()
            error_kind = (
                "invalid_escape"
                if exc.msg.startswith("Invalid \\")
                else "control_character"
                if "control character" in lowered_msg
                else "unterminated_string"
                if "unterminated string" in lowered_msg
                else "syntax_error"
            )
            details.update(
                json_candidate=origin,
                json_position=exc.pos,
                json_line=exc.lineno,
                json_column=exc.colno,
                json_error_kind=error_kind,
            )
            continue
        except (ValueError, RecursionError):
            raise QuestionResponseError("invalid_json", details) from None
        if isinstance(result, dict):
            return _checked_object(result, details)
        raise QuestionResponseError("json_not_object", details)
    raise QuestionResponseError("invalid_json", details)
