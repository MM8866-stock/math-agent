"""Tests for untrusted ZJW HTML sanitization."""

from app.services.zjw.html_sanitizer import sanitize_html_fragment


def test_sanitizer_removes_scripts_events_and_keeps_mathml():
    result = sanitize_html_fragment(
        """
        <div onclick="evil()">
          <script>alert(1)</script>
          <p style="color:red;background:url(https://evil.test/a.png)">题干</p>
          <math><mrow><mi>x</mi><mo>+</mo><mn>1</mn></mrow></math>
          <img src="https://zujuan.xkw.com/assets/q1.png" onerror="evil()" alt="图">
          <img src="http://127.0.0.1/private.png">
        </div>
        """,
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )

    assert "<script" not in result.html
    assert "onclick" not in result.html
    assert "onerror" not in result.html
    assert "background" not in result.html
    assert "<math>" in result.html
    assert "https://zujuan.xkw.com/assets/q1.png" in result.asset_urls
    assert "127.0.0.1" not in result.html
    assert "removed_tag:script" in result.warnings
    assert "removed_event_attr:onclick" in result.warnings
    assert "blocked_image_src:unsupported_host" in result.warnings


def test_sanitizer_records_relative_same_site_assets_without_downloading():
    result = sanitize_html_fragment(
        '<p><img src="/assets/q2.png" alt="图"></p>',
        base_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )

    assert '<img alt="图" src="/assets/q2.png"/>' in result.html
    assert result.asset_urls == ["https://zujuan.xkw.com/assets/q2.png"]


def test_sanitizer_blocks_unsafe_image_schemes_and_path_traversal():
    result = sanitize_html_fragment(
        '<img src="javascript:alert(1)"><img src="../secret.png"><img src="data:image/png;base64,AA==">'
    )

    assert "javascript:" not in result.html
    assert "../secret.png" not in result.html
    assert "data:image" not in result.html
    assert result.warnings.count("blocked_image_src:unsafe_scheme") == 2
    assert "blocked_image_src:path_traversal" in result.warnings
