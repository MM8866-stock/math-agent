"""Tests for ZJW render asset localization."""

from pathlib import Path

import pytest

from app.services.zjw.asset_localizer import ZjwAssetLocalizationError, localize_html_assets


def test_localize_html_assets_downloads_and_rewrites_same_site_images(tmp_path):
    """校验同站图片被下载并重写链接，站外图片记入告警。"""
    asset_dir = tmp_path / "zjw" / "assets"

    result = localize_html_assets(
        '<article><img src="/assets/q1.png" alt="图"><img src="https://evil.test/x.png"></article>',
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        asset_dir=asset_dir,
        storage_root=tmp_path,
        downloader=lambda url: f"payload:{url}".encode(),
        fail_on_missing=True,
    )

    assert "https://zujuan.xkw.com/assets/q1.png" not in result.html
    assert 'src="assets/' in result.html
    assert "evil.test" not in result.html
    assert len(result.assets) == 1
    assert result.assets[0].source_url == "https://zujuan.xkw.com/assets/q1.png"
    assert (asset_dir / Path(result.assets[0].relative_path).name).read_bytes().startswith(b"payload:")
    assert "blocked_image_src:unsupported_host" in result.warnings


def test_localize_html_assets_rejects_asset_dir_outside_storage_root(tmp_path):
    """校验资源目录越出 storage_root 时直接报错。"""
    with pytest.raises(ZjwAssetLocalizationError):
        localize_html_assets(
            '<img src="/assets/q1.png">',
            base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
            asset_dir=tmp_path.parent / "escaped",
            storage_root=tmp_path,
            downloader=lambda _url: b"",
        )


def test_localize_html_assets_can_degrade_missing_same_site_images(tmp_path):
    """校验同站图片下载失败时可降级为占位资源。"""
    asset_dir = tmp_path / "zjw" / "assets"

    def failing_downloader(_url: str) -> bytes:
        raise RuntimeError("remote image unavailable")

    result = localize_html_assets(
        '<article><img src="/assets/missing.png" alt="公式图"></article>',
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        asset_dir=asset_dir,
        storage_root=tmp_path,
        downloader=failing_downloader,
        fail_on_missing=False,
    )

    assert "asset_localize_failed:https://zujuan.xkw.com/assets/missing.png" in result.warnings
    assert 'data-zjw-missing-asset="true"' in result.html
    assert 'src="assets/missing-' in result.html
    assert len(result.assets) == 1
    assert result.assets[0].relative_path.endswith(".svg")
    assert (asset_dir / Path(result.assets[0].relative_path).name).exists()
