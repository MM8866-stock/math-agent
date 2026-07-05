"""URL validation and classification for ZJW source imports."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup


UrlPageType = Literal["detail", "list", "unknown"]
UrlInputKind = Literal[
    "manual_detail_url",
    "manual_list_url",
    "collector_detail_url",
    "browser_payload_source_url",
]

DEFAULT_SOURCE_SITE = "zujuan.xkw.com"
SUPPORTED_HOST_RE = re.compile(r"(^|\.)((zujuan\.)?xkw\.com|zujuan\.com)$", re.IGNORECASE)
DETAIL_URL_RE = re.compile(r"/\d+p\d+\.html$", re.IGNORECASE)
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
SENSITIVE_QUERY_KEYS = {"cookie", "token", "access_token", "auth", "session", "password"}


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
    """Normalize a supported URL by removing fragment and sorting query params."""

    raw = raw_url.strip()
    parsed = urlsplit(raw)
    if not parsed.scheme and not parsed.netloc:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "请输入完整 URL，而不是关键词")
    if parsed.scheme not in {"http", "https"}:
        raise UnsupportedSourceUrl("UNSUPPORTED_SOURCE_URL", "只支持 http/https URL")
    if not parsed.hostname:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "请输入完整 URL，而不是关键词")
    if parsed.username or parsed.password:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "URL 不得携带账号或密码")

    hostname = parsed.hostname.lower()
    if not SUPPORTED_HOST_RE.search(hostname):
        raise UnsupportedSourceUrl("UNSUPPORTED_SOURCE_URL", f"不支持的题源域名: {hostname}")

    if _contains_sensitive_query(parsed.query):
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "URL 不得携带 Cookie/Token 等会话信息")

    netloc = hostname
    if parsed.port:
        netloc = f"{netloc}:{parsed.port}"

    query = urlencode(sorted(parse_qsl(parsed.query, keep_blank_values=True)), doseq=True)
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", query, ""))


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
    """Return whether a host is in the approved ZJW/XKW source host set."""

    return bool(hostname and SUPPORTED_HOST_RE.search(hostname.lower()))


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
    return any(key.lower() in SENSITIVE_QUERY_KEYS for key, _ in parse_qsl(query, keep_blank_values=True))
