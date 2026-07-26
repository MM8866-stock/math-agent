"""组卷网访问受限的统一判定：页面文本关键词与 HTTP 状态码映射。

列表页（collector）、详情页（prepare_pdf）与发现任务此前各自维护
判定副本，关键词表和 reason 取值已经漂移（同一登录失效页一处返回
login_required、另一处返回 login_expired），导致审计与暂停原因不可比。
所有受限判定统一从本模块读取。
"""

# 401/403/429 与暂停原因的映射；三类都应暂停采集等待人工处理。
RESTRICTED_STATUS_REASONS = {
    401: "login_required",
    403: "access_restricted",
    429: "rate_limited",
}

_CAPTCHA_MARKERS = ("请输入验证码", "captcha", "人机验证")
_LOGIN_MARKERS = ("请先登录", "登录已失效", "login required", "session expired")
_ACCESS_MARKERS = (
    "访问过于频繁",
    "访问限制",
    "请求已受限",
    "access denied",
    "forbidden",
)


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
