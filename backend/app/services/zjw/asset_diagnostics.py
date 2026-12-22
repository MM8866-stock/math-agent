"""组卷网采集失败的安全边界；禁止传播 URL、响应正文或任意异常字符串。"""

from __future__ import annotations

import asyncio
import re
import socket
import ssl

import httpx

from app.services.zjw.question_cookie import ANSWER_IMAGE_HOST, PAGE_HOST
from app.services.zjw.restrictions import RESTRICTED_STATUS_REASONS
from app.services.zjw.url_rules import STATIC_ASSET_HOSTS

_RESTRICTION_MESSAGES = {
    "login_required": "需要重新登录",
    "captcha_required": "需要人工完成验证码验证",
    "access_restricted": "访问受限，请检查来源权限",
    "javascript_challenge": "需要浏览器验证，请人工确认来源访问状态",
    "challenge_runner_timeout": "浏览器验证超时，请人工确认来源访问状态",
    "unexpected_page": "结构与预期不符，请人工确认来源访问状态",
}

_NAMES = {
    "stem_formula": "题面公式图", "stem_image": "题面配图", "answer_image": "答案解析图",
    "answer_authorization": "答案授权接口", "answer_endpoint": "答案服务地址",
    "paper_html": "原卷页面", "session": "来源登录状态", "window": "采集窗口", "asset": "题目素材",
}
_CAUSES = {
    "rate_limited": "触发频率限制，已暂停采集",
    "source_restricted": "访问受限，请检查登录状态或访问权限后再试",
    "unexpected_content": "返回非图片内容，请检查来源登录状态和材料",
    "invalid_image": "无法解码，请核对原图",
    "response_too_large": "超过容量限制，请检查原图",
    "window_budget": "超过采集窗口容量，请检查单题材料大小",
    "compressed_response": "返回了不支持的压缩内容",
    "unsafe_redirect": "返回了不允许的重定向",
    "unapproved_target": "未通过来源安全校验",
    "answer_endpoint_unavailable": "不可用，请检查来源",
    "fetch_failed": "请求失败",
    "http_error": "请求失败",
    "dns": "域名解析失败", "tls": "安全连接校验失败",
    "connect_timeout": "建立连接超时", "read_timeout": "读取超时",
    "write_timeout": "发送超时", "pool_timeout": "等待连接超时",
    "timeout": "请求超时", "deadline_exceeded": "请求预算已耗尽",
    "network": "网络异常", "cancelled": "已取消",
}
_RETRY = {"dns", "network", "fetch_failed", "connect_timeout", "read_timeout", "write_timeout",
          "pool_timeout", "timeout", "deadline_exceeded"}
_MEDIA = {"image/png", "image/gif", "image/webp", "image/jpeg", "image/svg+xml", "image/bmp",
          "text/html", "application/json", "text/plain", "application/octet-stream", "text/javascript"}


def network_cause(exc: BaseException) -> str:
    """只看异常类型，不用可能含凭据的 str(exc)。"""
    for cls, value in ((httpx.ConnectTimeout, "connect_timeout"), (httpx.PoolTimeout, "pool_timeout"),
                       (httpx.WriteTimeout, "write_timeout"), (httpx.ReadTimeout, "read_timeout"),
                       ((httpx.TimeoutException, TimeoutError), "timeout"), (asyncio.CancelledError, "cancelled")):
        if isinstance(exc, cls):
            return value
    for _ in range(5):
        if isinstance(exc, socket.gaierror):
            return "dns"
        if isinstance(exc, ssl.SSLError):
            return "tls"
        if exc.__cause__ is None:
            break
        exc = exc.__cause__
    return "network"


def _number(value, low, high):
    return value if type(value) is int and low <= value <= high else None


def safe_diagnostic(exc, *, resource="asset", host=None, affected=(), elapsed_ms=None, cache_hit=None):
    """白名单投影；共享资源使用所有受影响题的来源序号，题目键仅接受系统生成格式。"""
    kind = getattr(exc, "request_kind", None)
    if kind in ("json", "session", "answer_endpoint"):
        resource = {"json": "answer_authorization", "session": "session", "answer_endpoint": "answer_endpoint"}[kind]
        host = PAGE_HOST
    if resource not in _NAMES:
        resource = "asset"
    status = _number(getattr(exc, "http_status", None), 100, 599)
    code = getattr(exc, "code", "fetch_failed")
    cause = getattr(exc, "cause_code", None) or code
    media = getattr(exc, "content_type", None)
    detail = {
        "resource_type": resource,
        "request_kind": kind if kind in {"image", "json", "session", "page", "answer_endpoint"} else None,
        "hostname": host if host in {PAGE_HOST, ANSWER_IMAGE_HOST, *STATIC_ASSET_HOSTS} else None,
        "http_status": status,
        "cause_code": cause if cause in _CAUSES else "fetch_failed",
        "error_code": code if code in _CAUSES else "fetch_failed",
        "content_type": (media if media in _MEDIA else "other") if media else None,
        "response_bytes": _number(getattr(exc, "response_bytes", None), 0, 2**40),
        "elapsed_ms": _number(elapsed_ms, 0, 2**31 - 1),
        "attempt_number": _number(getattr(exc, "attempt_number", None), 1, 100),
        "cache_hit": cache_hit if type(cache_hit) is bool else None,
    }
    reason = getattr(exc, "restriction_reason", None) or RESTRICTED_STATUS_REASONS.get(status)
    if code == "source_restricted" and isinstance(reason, str) and reason in _RESTRICTION_MESSAGES:
        detail["restriction_reason"] = reason
    orders = sorted({q["source_order"] for q in affected if _number(q.get("source_order"), 1, 99999)})
    if orders:
        detail["source_orders"] = orders
    keys = [q["question_key"] for q in affected if re.fullmatch(r"q\d{1,6}", str(q.get("question_key", "")))]
    if keys:
        detail["question_keys"] = keys
    numbers = [str(q["question_no"]) for q in affected if re.fullmatch(r"[0-9]{1,5}", str(q.get("question_no", "")))]
    if numbers and len(numbers) == len(affected):
        detail["question_numbers"] = numbers
    return {k: v for k, v in detail.items() if v is not None}


def describe(detail):
    status, cause = detail.get("http_status"), detail["cause_code"]
    restricted = detail["error_code"] == "source_restricted" or status in {401, 403, 429}
    if detail["error_code"] == "rate_limited":
        cause = "rate_limited"
    elif restricted:
        cause = "source_restricted"
    nums = detail.get("question_numbers")
    labels = nums or detail.get("source_orders") or []
    prefix = ""
    if labels:
        prefix = ("第" if nums else "来源第") + "、".join(map(str, labels[:5])) + ("等" if len(labels) > 5 else "") + "题"
    reason = _CAUSES[cause]
    if cause == "source_restricted":
        reason = _RESTRICTION_MESSAGES.get(detail.get("restriction_reason"), reason)
    if cause == "unexpected_content" and detail["resource_type"] in {"answer_endpoint", "answer_authorization", "paper_html"}:
        reason = "返回非预期内容，请检查来源"
    msg = prefix + _NAMES[detail["resource_type"]] + reason
    if status:
        msg += f"（HTTP {status}）"
    if cause == "rate_limited":
        return "ZJW_RATE_LIMITED", msg, False
    retryable = not restricted and (status in {408, 500, 502, 503, 504} if status else cause in _RETRY)
    return ("ZJW_SOURCE_RESTRICTED" if restricted else "ZJW_ASSET_UNAVAILABLE", msg, retryable)
