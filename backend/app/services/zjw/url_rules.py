"""URL validation and classification for ZJW source imports."""

from __future__ import annotations

from dataclasses import dataclass
import posixpath
import re
from typing import Literal
from urllib.parse import (
    parse_qsl,
    quote,
    unquote,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)

from bs4 import BeautifulSoup


UrlPageType = Literal["detail", "list", "unknown"]
UrlInputKind = Literal[
    "manual_detail_url",
    "manual_list_url",
    "collector_detail_url",
    "browser_payload_source_url",
]

DEFAULT_SOURCE_SITE = "zujuan.xkw.com"
# 来源页域：决定用户可以提交、后端会去抓取的试卷页面主机，保持最小集合。
SOURCE_PAGE_HOSTS = frozenset({"zujuan.xkw.com"})
SOURCE_PAGE_HOST_RE = re.compile(r"^zujuan\.xkw\.com$", re.IGNORECASE)
# 静态资源域：组卷网把公式与配图放在独立静态站点，渲染前需要按此表取回。
# 与来源页域分开，避免为了取图而放宽可提交页面的范围。
STATIC_ASSET_HOSTS = frozenset({"staticzujuan.xkw.com", "static.zxxk.com", "img.xkw.com"})
STATIC_ASSET_HOST_RE = re.compile(
    r"^(?:staticzujuan\.xkw\.com|static\.zxxk\.com|img\.xkw\.com)$",
    re.IGNORECASE,
)
APPROVED_ASSET_HOSTS = SOURCE_PAGE_HOSTS | STATIC_ASSET_HOSTS
DETAIL_URL_RE = re.compile(r"/\d+p(?P<external_id>\d+)\.html$", re.IGNORECASE)
BLOCKED_PATH_TOKENS = (
    "login",
    "captcha",
    "verify",
    "vip",
    "pay",
    "order",
    "user",
    "account",
)
SENSITIVE_QUERY_KEYS = {
    "accesstoken", "apikey", "auth", "authorization", "cookie", "idtoken",
    "jwt", "key", "password", "refreshtoken", "secret", "session",
    "signature", "token",
}
TRACKING_QUERY_KEYS = {
    "from",
    "spm",
    "source",
    "track",
    "tracking_id",
}
ALLOWED_QUERY_KEYS = {
    "a", "area", "b", "city", "difficulty", "exam_type", "grade", "page",
    "province", "subject", "type", "version", "worker", "year",
}


@dataclass(frozen=True)
class UrlClassification:
    """Normalized URL classification result."""

    submitted_url: str
    normalized_url: str | None
    page_type: UrlPageType
    input_kind: UrlInputKind | None
    source_site: str
    accepted: bool
    error_code: str | None = None
    error_message: str | None = None


class UnsupportedSourceUrl(ValueError):
    """Raised when a source URL cannot enter the ZJW import flow."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def normalize_url(raw_url: str) -> str:
    """Normalize one approved HTTPS ZJW URL without retaining tracking data."""

    raw = raw_url.strip()
    parsed = urlsplit(raw)
    if not parsed.scheme and not parsed.netloc:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "请输入完整 URL，而不是关键词")
    if parsed.scheme.lower() != "https":
        raise UnsupportedSourceUrl("UNSUPPORTED_SOURCE_URL", "只支持 HTTPS 组卷网 URL")
    if not parsed.hostname:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "请输入完整 URL，而不是关键词")
    if parsed.username or parsed.password:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "URL 不得携带账号或密码")

    hostname = parsed.hostname.lower().rstrip(".")
    if not SOURCE_PAGE_HOST_RE.fullmatch(hostname):
        raise UnsupportedSourceUrl("UNSUPPORTED_SOURCE_URL", f"不支持的题源域名: {hostname}")

    if parsed.port not in {None, 443}:
        raise UnsupportedSourceUrl("UNSUPPORTED_SOURCE_URL", "组卷网 URL 不得使用自定义端口")

    if _contains_sensitive_query(parsed.query):
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "URL 不得携带 Cookie/Token 等会话信息")

    path = _normalize_path(parsed.path)
    query = urlencode(
        sorted(
            (key, value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)
            if not _is_tracking_query_key(key) and key.lower() in ALLOWED_QUERY_KEYS
        ),
        doseq=True,
    )
    return urlunsplit(("https", hostname, path, query, ""))


def classify_source_url(raw_url: str, *, browser_payload: bool = False) -> UrlClassification:
    """Classify a submitted URL as detail/list/unsupported without network access."""

    submitted = raw_url.strip()
    if not submitted:
        return _unsupported(submitted, "UNSUPPORTED_INPUT_URL_TYPE", "URL 不能为空")

    try:
        normalized = normalize_url(submitted)
    except UnsupportedSourceUrl as exc:
        return _unsupported(submitted, exc.code, exc.message)

    parsed = urlsplit(normalized)
    source_site = source_site_from_url(normalized)
    lowered_path = parsed.path.lower()
    if _is_blocked_path(lowered_path):
        return _unsupported(submitted, "UNSUPPORTED_INPUT_URL_TYPE", "该 URL 属于登录、验证码或付费页面")

    if is_detail_url(normalized):
        return UrlClassification(
            submitted_url=submitted,
            normalized_url=normalized,
            page_type="detail",
            input_kind="browser_payload_source_url" if browser_payload else "manual_detail_url",
            source_site=source_site,
            accepted=True,
        )

    if browser_payload:
        return _unsupported(
            submitted,
            "UNSUPPORTED_INPUT_URL_TYPE",
            "浏览器 payload 的 source_url 必须是详情页 URL",
            normalized_url=normalized,
        )

    if is_supported_list_url(normalized):
        return UrlClassification(
            submitted_url=submitted,
            normalized_url=normalized,
            page_type="list",
            input_kind="manual_list_url",
            source_site=source_site,
            accepted=True,
        )

    return _unsupported(
        submitted,
        "UNSUPPORTED_INPUT_URL_TYPE",
        "仅支持公开试卷详情页或 /shijuan/ 列表页",
        normalized_url=normalized,
    )


def require_detail_url(raw_url: str, *, browser_payload: bool = False) -> UrlClassification:
    """Return a detail URL classification or raise an explicit validation error."""

    classification = classify_source_url(raw_url, browser_payload=browser_payload)
    if classification.accepted and classification.page_type == "detail":
        return classification
    if classification.accepted and classification.page_type != "detail":
        raise UnsupportedSourceUrl(
            "UNSUPPORTED_INPUT_URL_TYPE",
            "该入口必须使用详情页 URL",
        )
    raise UnsupportedSourceUrl(
        classification.error_code or "UNSUPPORTED_SOURCE_URL",
        classification.error_message or "不支持的详情页 URL",
    )


def make_collector_detail_url(raw_url: str) -> UrlClassification:
    """Validate a collector-discovered detail URL."""

    classification = require_detail_url(raw_url)
    return UrlClassification(
        submitted_url=classification.submitted_url,
        normalized_url=classification.normalized_url,
        page_type="detail",
        input_kind="collector_detail_url",
        source_site=classification.source_site,
        accepted=True,
    )


def is_detail_url(url: str) -> bool:
    """Return whether a normalized URL uses the supported detail-page shape."""

    parsed = urlsplit(url)
    return bool(DETAIL_URL_RE.search(parsed.path))


def extract_source_external_id(url: str) -> str | None:
    """Extract the stable ZJW paper id encoded in a detail URL path."""

    match = DETAIL_URL_RE.search(urlsplit(url).path)
    return match.group("external_id") if match else None


def contains_sensitive_query(raw_url: str) -> bool:
    """Return whether raw input contains a credential-like query key."""

    return _contains_sensitive_query(urlsplit(raw_url.strip()).query)


def is_supported_list_url(url: str) -> bool:
    """Return whether a normalized URL is an approved public paper list URL."""

    path = urlsplit(url).path.lower()
    return "/shijuan/" in path and not is_detail_url(url)


def collect_detail_urls_from_html(html: str, base_url: str, *, limit: int = 10) -> list[str]:
    """Extract normalized detail URLs from a list/search HTML document."""

    if limit <= 0:
        return []
    soup = BeautifulSoup(html, "html.parser")
    urls: list[str] = []
    seen: set[str] = set()
    for anchor in soup.select("a[href]"):
        href = urljoin(base_url, str(anchor.get("href") or ""))
        try:
            classification = make_collector_detail_url(href)
        except UnsupportedSourceUrl:
            continue
        normalized = classification.normalized_url
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        urls.append(normalized)
        if len(urls) >= limit:
            break
    return urls


def is_supported_source_host(hostname: str | None) -> bool:
    """Return whether a host is an approved ZJW/XKW paper-page host."""

    return bool(hostname and SOURCE_PAGE_HOST_RE.fullmatch(hostname.strip().lower()))


def is_supported_asset_host(hostname: str | None) -> bool:
    """Return whether a host may serve images for rendering (page or static site)."""

    host = (hostname or "").strip().lower().rstrip(".")
    return host in APPROVED_ASSET_HOSTS


def source_site_from_url(url: str) -> str:
    """Return the normalized source-site host for a supported URL."""

    host = (urlsplit(url).hostname or "").lower()
    return host or DEFAULT_SOURCE_SITE


def _unsupported(
    submitted_url: str,
    code: str,
    message: str,
    *,
    normalized_url: str | None = None,
) -> UrlClassification:
    return UrlClassification(
        submitted_url=submitted_url,
        normalized_url=normalized_url,
        page_type="unknown",
        input_kind=None,
        source_site=source_site_from_url(normalized_url) if normalized_url else DEFAULT_SOURCE_SITE,
        accepted=False,
        error_code=code,
        error_message=message,
    )


def _is_blocked_path(path: str) -> bool:
    return any(token in path for token in BLOCKED_PATH_TOKENS)


def _contains_sensitive_query(query: str) -> bool:
    return any(
        re.sub(r"[^a-z0-9]", "", key.lower()) in SENSITIVE_QUERY_KEYS
        for key, _ in parse_qsl(query, keep_blank_values=True)
    )


def _is_tracking_query_key(key: str) -> bool:
    lowered = key.lower()
    return lowered.startswith("utm_") or lowered in TRACKING_QUERY_KEYS


def _normalize_path(path: str) -> str:
    decoded = unquote(path or "/")
    if "\\" in decoded or "\x00" in decoded:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "URL 路径格式无效")
    trailing_slash = decoded.endswith("/")
    normalized = posixpath.normpath("/" + decoded.lstrip("/"))
    if trailing_slash and normalized != "/":
        normalized += "/"
    return quote(normalized, safe="/!$&'()*+,;=:@-._~")
