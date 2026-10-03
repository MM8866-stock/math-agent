"""Sanitize untrusted ZJW HTML fragments before persistence or rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
import ipaddress
import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment

from app.services.zjw.url_rules import is_supported_asset_host


ALLOWED_TAGS = {
    "article",
    "br",
    "caption",
    "div",
    "em",
    "h1",
    "h2",
    "h3",
    "i",
    "img",
    "li",
    "ol",
    "p",
    "section",
    "span",
    "strong",
    "sub",
    "sup",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
    "math",
    "mfrac",
    "mi",
    "mn",
    "mo",
    "mrow",
    "msqrt",
    "msub",
    "msup",
}
DROP_TAGS = {"script", "iframe", "object", "embed", "link", "meta", "style"}
MISSING_ASSET_ATTR = "data-zjw-missing-asset"
MISSING_ASSET_REASON_ATTR = "data-zjw-missing-reason"
MISSING_ASSET_REASONS = frozenset(
    {
        "empty_src",
        "fetch_failed",
        "malformed_url",
        "missing_src",
        "path_traversal",
        "relative_without_base",
        "unsafe_scheme",
        "unsupported_url",
    }
)
ALLOWED_ATTRS = {
    "alt",
    "class",
    "colspan",
    "data-difficulty",
    "data-knowledge",
    "data-no",
    "data-section",
    "data-type",
    MISSING_ASSET_ATTR,
    MISSING_ASSET_REASON_ATTR,
    "display",
    "rowspan",
    "src",
    "style",
    "title",
}
STYLE_UNSAFE_RE = re.compile(r"(url\s*\(|expression\s*\(|javascript:)", re.IGNORECASE)
PRIVATE_HOSTS = {"localhost", "0.0.0.0"}


@dataclass(frozen=True)
class SanitizedHtml:
    """Sanitized HTML plus resource URLs that need localization later."""

    html: str
    asset_urls: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def sanitize_html_fragment(html: str, *, base_url: str | None = None) -> SanitizedHtml:
    """Sanitize a source HTML fragment and collect same-site image URLs."""

    soup = BeautifulSoup(html or "", "html.parser")
    warnings: list[str] = []
    asset_urls: list[str] = []

    for comment in soup.find_all(string=lambda value: isinstance(value, Comment)):
        comment.extract()

    for tag in list(soup.find_all(True)):
        name = (tag.name or "").lower()
        if name in DROP_TAGS:
            tag.decompose()
            warnings.append(f"removed_tag:{name}")
            continue
        if name not in ALLOWED_TAGS:
            tag.unwrap()
            warnings.append(f"unwrapped_tag:{name}")
            continue

        cleaned_attrs: dict[str, object] = {}
        image_src_seen = False
        image_src_rejection: str | None = None
        existing_missing_reason = _safe_missing_reason(tag.get(MISSING_ASSET_REASON_ATTR))
        for attr_name, attr_value in list(tag.attrs.items()):
            attr_key = attr_name.lower()
            if attr_key.startswith("on"):
                warnings.append(f"removed_event_attr:{attr_key}")
                continue
            if attr_key not in ALLOWED_ATTRS:
                continue
            # Missing-asset metadata is derived below from the sanitized src. Never
            # retain attacker-controlled marker values or rejected source details.
            if attr_key in {MISSING_ASSET_ATTR, MISSING_ASSET_REASON_ATTR}:
                continue
            if attr_key == "style":
                style_value = _attr_to_text(attr_value)
                if STYLE_UNSAFE_RE.search(style_value):
                    warnings.append("removed_unsafe_style")
                    continue
                cleaned_attrs[attr_key] = style_value
                continue
            if attr_key == "src" and name == "img":
                image_src_seen = True
                normalized_src, image_src_rejection = _sanitize_image_src_result(
                    _attr_to_text(attr_value),
                    base_url=base_url,
                    asset_urls=asset_urls,
                    warnings=warnings,
                )
                if normalized_src:
                    cleaned_attrs[attr_key] = normalized_src
                continue
            cleaned_attrs[attr_key] = attr_value

        if name == "img" and "src" not in cleaned_attrs:
            if not image_src_seen:
                warnings.append("blocked_image_src:missing")
            reason = image_src_rejection or existing_missing_reason or "missing_src"
            cleaned_attrs[MISSING_ASSET_ATTR] = "true"
            cleaned_attrs[MISSING_ASSET_REASON_ATTR] = reason
        if name == "table" and tag.get("name") == "optionsTable":
            # 网站用 name 标记选项布局；转换为固定样式类，不保留任意 name 属性。
            classes = list(tag.get("class") or [])
            if "ques-option" not in classes:
                classes.append("ques-option")
            cleaned_attrs["class"] = classes
        tag.attrs = cleaned_attrs

    return SanitizedHtml(html=str(soup), asset_urls=asset_urls, warnings=warnings)


def _sanitize_image_src(
    value: str,
    *,
    base_url: str | None,
    asset_urls: list[str],
    warnings: list[str],
) -> str | None:
    """Compatibility wrapper returning only the accepted source value."""

    normalized, _ = _sanitize_image_src_result(
        value,
        base_url=base_url,
        asset_urls=asset_urls,
        warnings=warnings,
    )
    return normalized


def _sanitize_image_src_result(
    value: str,
    *,
    base_url: str | None,
    asset_urls: list[str],
    warnings: list[str],
) -> tuple[str | None, str | None]:
    src = value.strip()
    if not src:
        warnings.append("blocked_image_src:empty")
        return None, "empty_src"
    lowered = src.lower()
    if lowered.startswith(("javascript:", "data:", "file:", "ftp:")):
        warnings.append("blocked_image_src:unsafe_scheme")
        return None, "unsafe_scheme"

    try:
        parsed = urlsplit(src)
    except ValueError:
        warnings.append("blocked_image_src:malformed_url")
        return None, "malformed_url"
    if ".." in parsed.path.split("/"):
        warnings.append("blocked_image_src:path_traversal")
        return None, "path_traversal"
    # 相对 URL 和 //host/path 都必须先绑定到已经验证的来源页，不能把无 scheme
    # 的地址直接当作外站资源校验。
    if not parsed.scheme:
        if not base_url:
            warnings.append("blocked_image_src:relative_without_base")
            return None, "relative_without_base"
        try:
            absolute = urljoin(base_url, src)
        except ValueError:
            warnings.append("blocked_image_src:malformed_url")
            return None, "malformed_url"
    else:
        absolute = src
    if not is_allowed_asset_url(absolute):
        warnings.append("blocked_image_src:unsupported_host")
        return None, "unsupported_url"
    asset_urls.append(absolute)
    return src, None


def is_allowed_asset_url(url: str) -> bool:
    """Return whether an absolute image URL may be fetched and rendered.

    仅允许 HTTPS 的默认端口，禁止 URL 凭据、内网 literal 与非白名单主机。
    下载器会在 DNS 解析与连接阶段继续验证并钉扎公网 IP。
    """

    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in {None, 443}:
        return False
    host = (parsed.hostname or "").lower().rstrip(".")
    if _is_private_host(host):
        return False
    return is_supported_asset_host(host)


def _is_private_host(host: str) -> bool:
    if not host or host in PRIVATE_HOSTS or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved


def _attr_to_text(value: object) -> str:
    if isinstance(value, list):
        return " ".join(str(item) for item in value)
    return str(value)


def _safe_missing_reason(value: object) -> str | None:
    reason = _attr_to_text(value).strip().lower() if value is not None else ""
    return reason if reason in MISSING_ASSET_REASONS else None
