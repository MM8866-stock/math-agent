"""组卷网访问受限的统一判定：页面结构、HTTP 状态码与已知风控提示图映射。

列表页（collector）、详情页（prepare_pdf）与发现任务此前各自维护
判定副本，关键词表和 reason 取值已经漂移（同一登录失效页一处返回
login_required、另一处返回 login_expired），导致审计与暂停原因不可比。
所有受限判定统一从本模块读取。
"""

import hashlib
from typing import Literal

from bs4 import BeautifulSoup

PageKind = Literal["paper", "list"]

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

# 判定只看页面结构，不看可见文字：试卷正文（如英语选项 forbidden）会命中任何关键词表。
# 详情页必有题目节点，列表页（含“没有试卷”的空页）必有 section.exam-box。
_EXPECTED_SELECTORS = {
    "paper": ".tk-quest-item, .exam-item__cnt, .zjw-question",
    "list": "section.exam-box",
}
_WAF_COOKIE_NAMES = ("acw_sc__v2", "acw_sc__v3")


def challenge_reason(html: str) -> str | None:
    """识别组卷网脚本校验页或阿里云 WAF 拦截页；其余返回 None。

    脚本校验页：``<body onload="check()">`` 加隐藏参数 ``#parm_0``。
    WAF 页：``aliyun_waf_*`` meta 或写 ``acw_sc__*`` Cookie 的脚本；无脚本时无法离线求解，按访问受限处理。
    """

    soup = BeautifulSoup(html, "html.parser")
    return _challenge_reason(soup)


def _challenge_reason(soup: BeautifulSoup) -> str | None:
    scripts = soup.find_all("script")
    if soup.select_one("input#parm_0") is not None or "check()" in str(
        (soup.body.get("onload") if soup.body else "") or ""
    ):
        return "javascript_challenge" if scripts else "access_restricted"
    waf_script = any(name in (script.string or "") for script in scripts for name in _WAF_COOKIE_NAMES)
    if waf_script or soup.select_one('meta[name^="aliyun_waf_"]') is not None:
        return "javascript_challenge" if scripts else "access_restricted"
    return None


def page_restriction(html: str, kind: PageKind) -> str | None:
    """按页面类型校验结构：有预期内容返回 None，否则返回校验页原因或 unexpected_page。"""

    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one(_EXPECTED_SELECTORS[kind]) is not None:
        return None
    return _challenge_reason(soup) or "unexpected_page"
