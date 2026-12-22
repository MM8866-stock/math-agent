"""组卷网访问受限的统一判定：页面文本关键词、HTTP 状态码与已知风控提示图映射。

列表页（collector）、详情页（prepare_pdf）与发现任务此前各自维护
判定副本，关键词表和 reason 取值已经漂移（同一登录失效页一处返回
login_required、另一处返回 login_expired），导致审计与暂停原因不可比。
所有受限判定统一从本模块读取。
"""

import hashlib

# 401/403/429 与暂停原因的映射；三类都应暂停采集等待人工处理。
RESTRICTED_STATUS_REASONS = {
    401: "login_required",
    403: "access_restricted",
    429: "rate_limited",
}

# 组卷网会员解析接口触发频率限制时，会返回“访问过于频繁，请稍后再试！”提示图；
# 以下为其已确认的固定响应 PNG SHA-256 摘要，用于在存储或转写前第一时间熔断。
KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256 = frozenset({
    "c9f5c329f2c255dc61aeb210d2a98ce5ba829fff8a3309290e6fedd0808b085a",
    "7a6fb9656eb41f0c7f29addefe103cd2e01136a9c33c477c193a85e48c1dde29",
})


def is_rate_limited_answer_image(content: bytes) -> bool:
    """判断下载到的答案/解析图片是否命中已知组卷网风控拦截提示图。"""
    if not isinstance(content, (bytes, bytearray)) or not content:
        return False
    return hashlib.sha256(content).hexdigest() in KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256

_CAPTCHA_MARKERS = ("请输入验证码", "captcha", "人机验证")
_LOGIN_MARKERS = ("请先登录", "登录已失效", "login required", "session expired")
_ACCESS_MARKERS = (
    "访问过于频繁",
    "访问限制",
    "请求已受限",
    "access denied",
    "forbidden",
)

_JAVASCRIPT_CHALLENGE_MARKERS = (
    "body onload=\"check()\"",
    "function check()",
    "document.cookie",
    "getelementbyid('parm_0')",
    'getelementbyid("parm_0")',
)
# 挑战页的隐藏 textarea 也会进入 visible_text。只有带脚本的验证页才交给离线浏览器。
_WAF_CHALLENGE_MARKERS = ("aliyun_waf_", "acw_sc__v2", "acw_sc__v3")
_QUESTION_DOM_MARKERS = ("exam-item__cnt", "tk-quest-item", "zjw-question")


def restriction_reason(visible_text: str) -> str | None:
    """从页面可见文本识别访问受限原因；非受限页返回 None。"""

    lowered = visible_text.lower()
    if any(marker in lowered for marker in _CAPTCHA_MARKERS):
        return "captcha_required"
    if any(marker in lowered for marker in _LOGIN_MARKERS):
        return "login_required"
    if any(marker in lowered for marker in _ACCESS_MARKERS):
        return "access_restricted"
    return None


def restriction_reason_from_html(visible_text: str, html: str) -> str | None:
    """识别可见文本或脚本挑战导致的访问受限。"""

    reason = restriction_reason(visible_text)
    if reason is not None:
        return reason
    normalized_html = " ".join(html.lower().split())
    if any(marker in normalized_html for marker in _QUESTION_DOM_MARKERS):
        return None
    if any(marker in normalized_html for marker in _WAF_CHALLENGE_MARKERS):
        return "javascript_challenge" if "<script" in normalized_html else "access_restricted"
    if visible_text.strip():
        return None
    if any(marker in normalized_html for marker in _JAVASCRIPT_CHALLENGE_MARKERS):
        return "javascript_challenge"
    return None
