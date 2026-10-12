"""Tests for ZJW render asset localization."""

from pathlib import Path

import pytest

from app.services.zjw.asset_localizer import ZjwAssetLocalizationError, localize_html_assets


def test_localize_html_assets_downloads_and_rewrites_same_site_images(tmp_path):
    """校验同站图片被下载并重写链接，站外图片记入告警并降级为占位资源。"""
    asset_dir = tmp_path / "zjw" / "assets"

    result = localize_html_assets(
        '<article><img src="/assets/q1.png" alt="图"><img src="https://evil.test/x.png"></article>',
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        asset_dir=asset_dir,
        storage_root=tmp_path,
        downloader=lambda url: f"payload:{url}".encode(),
        fail_on_missing=False,
    )

    assert "https://zujuan.xkw.com/assets/q1.png" not in result.html
    assert 'src="assets/' in result.html
    assert "evil.test" not in result.html
    # 站外图片被 sanitizer 拦下后不再静默丢弃，而是补一个缺图占位 svg。
    assert [asset.source_url for asset in result.assets] == [
        "https://zujuan.xkw.com/assets/q1.png",
        "sanitized-image/2",
    ]
    assert (asset_dir / Path(result.assets[0].relative_path).name).read_bytes().startswith(b"payload:")
    assert "blocked_image_src:unsupported_host" in result.warnings
    assert "asset_localize_blocked:sanitized-image/2" in result.warnings


def test_localize_html_assets_fails_on_sanitizer_blocked_image(tmp_path):
    """校验 fail_on_missing 下被 sanitizer 拒绝的图片会终止渲染而不是只记告警。

    38a2c4d9 起，「缺图不再静默丢弃」把 sanitizer 标记的 <img> 也计为缺图，
    因此 fail_on_missing=True（默认）遇到站外图片时以 asset_localize_blocked 报错，
    避免产出缺图的试卷。
    """
    with pytest.raises(
        ZjwAssetLocalizationError, match="asset_localize_blocked:sanitized-image/2"
    ):
        localize_html_assets(
            '<article><img src="/assets/q1.png" alt="图"><img src="https://evil.test/x.png"></article>',
            base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
            asset_dir=tmp_path / "zjw" / "assets",
            storage_root=tmp_path,
            downloader=lambda url: f"payload:{url}".encode(),
            fail_on_missing=True,
        )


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

    # 告警里的 URL 经 _redacted 归一化：只保留 host + path，去掉 scheme。
    assert "asset_localize_failed:zujuan.xkw.com/assets/missing.png" in result.warnings
    assert 'data-zjw-missing-asset="true"' in result.html
    assert 'src="assets/missing-' in result.html
    assert len(result.assets) == 1
    assert result.assets[0].relative_path.endswith(".svg")
    assert (asset_dir / Path(result.assets[0].relative_path).name).exists()
