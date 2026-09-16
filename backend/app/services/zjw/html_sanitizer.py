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
ALLOWED_ATTRS = {
    "alt",
    "class",
    "colspan",
    "data-difficulty",
    "data-knowledge",
    "data-no",
    "data-section",
    "data-type",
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
        for attr_name, attr_value in list(tag.attrs.items()):
            attr_key = attr_name.lower()
            if attr_key.startswith("on"):
                warnings.append(f"removed_event_attr:{attr_key}")
                continue
            if attr_key not in ALLOWED_ATTRS:
                continue
            if attr_key == "style":
                style_value = _attr_to_text(attr_value)
                if STYLE_UNSAFE_RE.search(style_value):
                    warnings.append("removed_unsafe_style")
                    continue
                cleaned_attrs[attr_key] = style_value
                continue
            if attr_key == "src" and name == "img":
                normalized_src = _sanitize_image_src(
                    _attr_to_text(attr_value),
                    base_url=base_url,
                    asset_urls=asset_urls,
                    warnings=warnings,
                )
                if normalized_src:
                    cleaned_attrs[attr_key] = normalized_src
                continue
            cleaned_attrs[attr_key] = attr_value
        tag.attrs = cleaned_attrs

    return SanitizedHtml(html=str(soup), asset_urls=asset_urls, warnings=warnings)


def _sanitize_image_src(
    value: str,
    *,
    base_url: str | None,
    asset_urls: list[str],
    warnings: list[str],
) -> str | None:
    src = value.strip()
    if not src:
        return None
    lowered = src.lower()
    if lowered.startswith(("javascript:", "data:", "file:", "ftp:")):
        warnings.append("blocked_image_src:unsafe_scheme")
        return None

    parsed = urlsplit(src)
    if not parsed.scheme and not parsed.netloc:
        if ".." in parsed.path.split("/"):
            warnings.append("blocked_image_src:path_traversal")
            return None
        if base_url:
            absolute = urljoin(base_url, src)
            if is_allowed_asset_url(absolute):
                asset_urls.append(absolute)
        return src

    if not is_allowed_asset_url(src):
        warnings.append("blocked_image_src:unsupported_host")
        return None

    asset_urls.append(src)
    return src


def is_allowed_asset_url(url: str) -> bool:
    """Return whether an absolute image URL may be fetched and rendered.

    取回前后共用同一判定：sanitize 阶段决定 src 是否保留，下载阶段必须对
    每一跳重新校验，否则重定向可以绕过白名单打到内网。
    """

    parsed = urlsplit(url)
    if parsed.scheme not in {"http", "https"}:
        return False
    host = (parsed.hostname or "").lower()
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
