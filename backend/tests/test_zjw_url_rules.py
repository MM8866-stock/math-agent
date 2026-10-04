"""Tests for ZJW URL validation and classification."""

from app.services.zjw.url_rules import (
    UnsupportedSourceUrl,
    classify_source_url,
    collect_detail_urls_from_html,
    normalize_url,
    require_detail_url,
)


def test_classify_detail_url_normalizes_fragment_and_source_site():
    """校验详情链接被归一化并识别来源站点。"""
    result = classify_source_url("https://zujuan.xkw.com/gzsx/shijuan/123p1.html?b=2&a=1#top")

    assert result.accepted is True
    assert result.page_type == "detail"
    assert result.input_kind == "manual_detail_url"
    assert result.source_site == "zujuan.xkw.com"
    assert result.normalized_url == "https://zujuan.xkw.com/gzsx/shijuan/123p1.html?a=1&b=2"


def test_classify_list_url_and_browser_payload_detail_requirement():
    """校验列表链接可通过，而浏览器载荷链接不被接受。"""
    list_result = classify_source_url("https://zujuan.xkw.com/gzsx/shijuan/")
    payload_result = classify_source_url(
        "https://zujuan.xkw.com/gzsx/shijuan/",
        browser_payload=True,
    )

    assert list_result.accepted is True
    assert list_result.page_type == "list"
    assert list_result.input_kind == "manual_list_url"
    assert payload_result.accepted is False
    assert payload_result.error_code == "UNSUPPORTED_INPUT_URL_TYPE"


def test_unsupported_urls_are_rejected_before_collection():
    """校验不支持的链接在采集前就被拒绝。"""
    assert classify_source_url("函数试卷").error_code == "UNSUPPORTED_INPUT_URL_TYPE"
    assert classify_source_url("https://example.com/gzsx/shijuan/123p1.html").error_code == (
        "UNSUPPORTED_SOURCE_URL"
    )
    assert classify_source_url("https://zujuan.xkw.com/gzsx/login/").error_code == (
        "UNSUPPORTED_INPUT_URL_TYPE"
    )
    assert classify_source_url(
        "https://zujuan.xkw.com/gzsx/shijuan/123p1.html?token=secret"
    ).error_code == "UNSUPPORTED_INPUT_URL_TYPE"


def test_require_detail_url_raises_explicit_code_for_list_url():
    """校验 require_detail_url 对列表链接抛出明确错误码。"""
    try:
        require_detail_url("https://zujuan.xkw.com/gzsx/shijuan/")
    except UnsupportedSourceUrl as exc:
        assert exc.code == "UNSUPPORTED_INPUT_URL_TYPE"
    else:
        raise AssertionError("require_detail_url should reject list URLs")


def test_collect_detail_urls_from_html_deduplicates_and_limits():
    """校验从 HTML 收集详情链接会去重并限制数量。"""
    html = """
    <a href="/gzsx/shijuan/10001p1.html">A</a>
    <a href="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html#dup">dup</a>
    <a href="/gzsx/shijuan/10002p1.html">B</a>
    <a href="https://example.com/gzsx/shijuan/999p1.html">bad</a>
    """

    assert collect_detail_urls_from_html(
        html,
        "https://zujuan.xkw.com/gzsx/shijuan/",
        limit=1,
    ) == ["https://zujuan.xkw.com/gzsx/shijuan/10001p1.html"]
    assert collect_detail_urls_from_html(
        html,
        "https://zujuan.xkw.com/gzsx/shijuan/",
        limit=10,
    ) == [
        "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        "https://zujuan.xkw.com/gzsx/shijuan/10002p1.html",
    ]


def test_normalize_url_rejects_userinfo():
    """校验带 userinfo 的链接被拒绝。"""
    try:
        normalize_url("https://user:pass@zujuan.xkw.com/gzsx/shijuan/123p1.html")
    except UnsupportedSourceUrl as exc:
        assert exc.code == "UNSUPPORTED_INPUT_URL_TYPE"
    else:
        raise AssertionError("userinfo URLs must be rejected")
