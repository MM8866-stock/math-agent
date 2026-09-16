"""Localize ZJW HTML assets before Playwright rendering."""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup, Tag

from app.services.zjw.html_sanitizer import is_allowed_asset_url, sanitize_html_fragment


class ZjwAssetLocalizationError(ValueError):
    """Raised when a render asset cannot be localized safely."""


AssetDownloader = Callable[[str], bytes]
InlineAssetFetcher = Callable[[str], "FetchedAsset"]

# 单图与整卷预算：一份试卷可能有上百张公式图，必须同时挡住超大单图和总量膨胀。
MAX_INLINE_ASSET_BYTES = 2 * 1024 * 1024
MAX_INLINE_TOTAL_BYTES = 48 * 1024 * 1024
MAX_INLINE_REDIRECTS = 3
ALLOWED_ASSET_MEDIA_TYPES = {
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/svg+xml",
    "image/webp",
}


@dataclass(frozen=True)
class LocalizedAsset:
    """One downloaded asset used by a normalized paper or preview."""

    source_url: str
    relative_path: str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class LocalizedHtml:
    """Sanitized HTML with image URLs rewritten to local assets."""

    html: str
    assets: list[LocalizedAsset] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def manifest(self) -> dict:
        """Return a stable JSON-serializable asset manifest."""

        return {
            "assets": [
                {
                    "source_url": asset.source_url,
                    "relative_path": asset.relative_path,
                    "sha256": asset.sha256,
                    "byte_size": asset.byte_size,
                }
                for asset in self.assets
            ],
            "warnings": self.warnings,
        }


def localize_html_assets(
    html: str,
    *,
    base_url: str | None,
    asset_dir: Path,
    storage_root: Path,
    downloader: AssetDownloader | None = None,
    fail_on_missing: bool = True,
) -> LocalizedHtml:
    """Sanitize HTML, download same-site images, and rewrite ``img`` tags."""

    _require_inside(asset_dir, storage_root)
    sanitized = sanitize_html_fragment(html, base_url=base_url)
    soup = BeautifulSoup(sanitized.html, "html.parser")
    asset_dir.mkdir(parents=True, exist_ok=True)

    fetch = downloader or _download_asset
    localized_by_url: dict[str, LocalizedAsset] = {}
    missing_urls: set[str] = set()
    warnings = list(sanitized.warnings)

    for source_url in sanitized.asset_urls:
        if source_url in localized_by_url:
            continue
        try:
            payload = fetch(source_url)
            localized = _write_asset(source_url, payload, asset_dir=asset_dir)
        except Exception as exc:
            warning = f"asset_localize_failed:{source_url}"
            if fail_on_missing:
                raise ZjwAssetLocalizationError(warning) from exc
            warnings.append(warning)
            localized = _write_missing_asset_placeholder(source_url, asset_dir=asset_dir)
            missing_urls.add(source_url)
        localized_by_url[source_url] = localized

    for img in soup.find_all("img"):
        src = str(img.get("src") or "").strip()
        if not src:
            continue
        resolved = urljoin(base_url, src) if base_url else src
        localized = localized_by_url.get(resolved)
        if localized:
            img["src"] = localized.relative_path
            if resolved in missing_urls:
                img["data-zjw-missing-asset"] = "true"
                img["alt"] = img.get("alt") or "missing image"
                img["title"] = "missing image"

    return LocalizedHtml(
        html=str(soup),
        assets=list(localized_by_url.values()),
        warnings=warnings,
    )


def _download_asset(url: str) -> bytes:
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            response = httpx.get(url, timeout=30.0, follow_redirects=True)
            response.raise_for_status()
            return response.content
        except httpx.HTTPError as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.5 * (attempt + 1))
    if last_error is not None:
        raise last_error
    raise ZjwAssetLocalizationError(f"asset_download_failed:{url}")


def _write_asset(source_url: str, payload: bytes, *, asset_dir: Path) -> LocalizedAsset:
    digest = hashlib.sha256(payload).hexdigest()
    suffix = _safe_asset_suffix(source_url)
    filename = f"{digest[:24]}{suffix}"
    target = asset_dir / filename
    _require_inside(target, asset_dir)
    target.write_bytes(payload)
    return LocalizedAsset(
        source_url=source_url,
        relative_path=f"assets/{filename}",
        sha256=digest,
        byte_size=len(payload),
    )


def _write_missing_asset_placeholder(source_url: str, *, asset_dir: Path) -> LocalizedAsset:
    payload = _missing_asset_svg(source_url)
    digest = hashlib.sha256(payload).hexdigest()
    filename = f"missing-{digest[:24]}.svg"
    target = asset_dir / filename
    _require_inside(target, asset_dir)
    target.write_bytes(payload)
    return LocalizedAsset(
        source_url=source_url,
        relative_path=f"assets/{filename}",
        sha256=digest,
        byte_size=len(payload),
    )


def _missing_asset_svg(source_url: str) -> bytes:
    url_digest = hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:12]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="480" height="120" viewBox="0 0 480 120">
  <rect width="480" height="120" fill="#f8fafc" stroke="#94a3b8" stroke-dasharray="8 6"/>
  <text x="24" y="54" font-family="Arial, sans-serif" font-size="18" fill="#334155">image unavailable</text>
  <text x="24" y="84" font-family="Arial, sans-serif" font-size="13" fill="#64748b">asset {url_digest}</text>
</svg>
""".encode("utf-8")


def _safe_asset_suffix(url: str) -> str:
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        return suffix
    return ".bin"


def _require_inside(path: Path, base: Path) -> None:
    resolved = path.resolve()
    resolved_base = base.resolve()
    if resolved != resolved_base and resolved_base not in resolved.parents:
        raise ZjwAssetLocalizationError("ZJW asset path escaped storage root")


@dataclass(frozen=True)
class FetchedAsset:
    """One asset payload fetched for inlining."""

    content: bytes
    media_type: str


@dataclass(frozen=True)
class InlinedAsset:
    """One image rewritten into a ``data:`` URI inside render HTML."""

    source_url: str
    media_type: str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class InlinedHtml:
    """Render HTML whose images no longer need any network access."""

    html: str
    assets: list[InlinedAsset] = field(default_factory=list)
    missing_source_urls: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def manifest(self) -> dict:
        """Return a stable JSON-serializable inline summary."""

        return {
            "mode": "data_uri",
            "inlined_count": len(self.assets),
            "missing_count": len(self.missing_source_urls),
            "total_byte_size": sum(asset.byte_size for asset in self.assets),
            "assets": [
                {
                    "source_url": asset.source_url,
                    "media_type": asset.media_type,
                    "sha256": asset.sha256,
                    "byte_size": asset.byte_size,
                }
                for asset in self.assets
            ],
            "missing_source_urls": list(self.missing_source_urls),
            "warnings": self.warnings,
        }


def inline_html_assets(
    html: str,
    *,
    base_url: str | None,
    fetcher: InlineAssetFetcher | None = None,
) -> InlinedHtml:
    """Rewrite remote ``img`` sources into ``data:`` URIs for offline rendering.

    渲染器按设计不允许任何 http(s) 请求，因此公式与配图必须在后端取回后内联。
    取不到的图片降级为占位图并记录事实，保证整卷仍能出 PDF 而不是整份失败。
    """

    soup = BeautifulSoup(html or "", "html.parser")
    fetch = fetcher or _fetch_inline_asset
    inlined_by_url: dict[str, InlinedAsset] = {}
    data_uri_by_url: dict[str, str] = {}
    missing_source_urls: list[str] = []
    warnings: list[str] = []
    total_bytes = 0

    for img in soup.find_all("img"):
        raw_src = str(img.get("src") or "").strip()
        if not raw_src or raw_src.lower().startswith("data:"):
            continue
        resolved = urljoin(base_url, raw_src) if base_url else raw_src
        if resolved in data_uri_by_url:
            img["src"] = data_uri_by_url[resolved]
            continue
        if resolved in missing_source_urls:
            img["src"] = _missing_asset_data_uri(resolved)
            _mark_missing_img(img)
            continue
        if not is_allowed_asset_url(resolved):
            warnings.append(f"inline_asset_blocked:{_redacted(resolved)}")
            missing_source_urls.append(resolved)
            img["src"] = _missing_asset_data_uri(resolved)
            _mark_missing_img(img)
            continue
        if total_bytes >= MAX_INLINE_TOTAL_BYTES:
            warnings.append(f"inline_asset_budget_exceeded:{_redacted(resolved)}")
            missing_source_urls.append(resolved)
            img["src"] = _missing_asset_data_uri(resolved)
            _mark_missing_img(img)
            continue
        try:
            fetched = fetch(resolved)
        except Exception:
            warnings.append(f"inline_asset_failed:{_redacted(resolved)}")
            missing_source_urls.append(resolved)
            img["src"] = _missing_asset_data_uri(resolved)
            _mark_missing_img(img)
            continue
        encoded = base64.b64encode(fetched.content).decode("ascii")
        data_uri = f"data:{fetched.media_type};base64,{encoded}"
        inlined_by_url[resolved] = InlinedAsset(
            source_url=resolved,
            media_type=fetched.media_type,
            sha256=hashlib.sha256(fetched.content).hexdigest(),
            byte_size=len(fetched.content),
        )
        data_uri_by_url[resolved] = data_uri
        total_bytes += len(fetched.content)
        img["src"] = data_uri

    return InlinedHtml(
        html=str(soup),
        assets=list(inlined_by_url.values()),
        missing_source_urls=missing_source_urls,
        warnings=warnings,
    )


def _fetch_inline_asset(url: str) -> FetchedAsset:
    """Fetch one image, re-checking the host allowlist on every redirect hop."""

    current = url
    for _ in range(MAX_INLINE_REDIRECTS + 1):
        if not is_allowed_asset_url(current):
            raise ZjwAssetLocalizationError("inline asset host not allowed")
        with httpx.stream(
            "GET",
            current,
            timeout=30.0,
            follow_redirects=False,
        ) as response:
            if response.is_redirect:
                location = response.headers.get("location", "")
                if not location:
                    raise ZjwAssetLocalizationError("inline asset redirect missing location")
                current = urljoin(current, location)
                continue
            response.raise_for_status()
            media_type = _validated_media_type(response.headers.get("content-type", ""))
            declared = response.headers.get("content-length")
            if declared is not None and declared.isdigit():
                if int(declared) > MAX_INLINE_ASSET_BYTES:
                    raise ZjwAssetLocalizationError("inline asset too large")
            chunks: list[bytes] = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_INLINE_ASSET_BYTES:
                    raise ZjwAssetLocalizationError("inline asset too large")
                chunks.append(chunk)
            payload = b"".join(chunks)
            if not payload:
                raise ZjwAssetLocalizationError("inline asset empty")
            return FetchedAsset(content=payload, media_type=media_type)
    raise ZjwAssetLocalizationError("inline asset too many redirects")


def _validated_media_type(content_type: str) -> str:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in ALLOWED_ASSET_MEDIA_TYPES:
        raise ZjwAssetLocalizationError("inline asset media type not allowed")
    return media_type


def _mark_missing_img(img: Tag) -> None:
    img["data-zjw-missing-asset"] = "true"
    img["alt"] = img.get("alt") or "missing image"
    img["title"] = "missing image"


def _missing_asset_data_uri(source_url: str) -> str:
    encoded = base64.b64encode(_missing_asset_svg(source_url)).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _redacted(url: str) -> str:
    parsed = urlsplit(url)
    host = parsed.hostname or "unknown-host"
    return f"{host}{parsed.path}"
