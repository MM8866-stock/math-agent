"""Localize ZJW HTML assets before Playwright rendering."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from app.services.zjw.html_sanitizer import sanitize_html_fragment


class ZjwAssetLocalizationError(ValueError):
    """Raised when a render asset cannot be localized safely."""


AssetDownloader = Callable[[str], bytes]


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
            continue
        localized_by_url[source_url] = localized

    for img in soup.find_all("img"):
        src = str(img.get("src") or "").strip()
        if not src:
            continue
        resolved = urljoin(base_url, src) if base_url else src
        localized = localized_by_url.get(resolved)
        if localized:
            img["src"] = localized.relative_path

    return LocalizedHtml(
        html=str(soup),
        assets=list(localized_by_url.values()),
        warnings=warnings,
    )


def _download_asset(url: str) -> bytes:
    response = httpx.get(url, timeout=30.0, follow_redirects=True)
    response.raise_for_status()
    return response.content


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
