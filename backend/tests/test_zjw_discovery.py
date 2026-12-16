"""模块职责：后端自动化测试（backend/tests/test_zjw_discovery.py）。"""

import gzip
from pathlib import Path

import httpx
import pytest

from app.services.imports.zjw_discovery import (
    DiscoveryLimits,
    DiscoveryStatus,
    classify_submitted_urls,
    discover_zjw_urls,
)
from app.services.zjw.collector import (
    FetchedHtml,
    ResponseTooLarge,
    SafeHtmlFetcher,
    UnsafeRedirect,
    load_collector_report,
    parse_detail_page,
    parse_list_page,
    write_skip_file,
)
from app.services.zjw.url_rules import (
    UnsupportedSourceUrl,
    classify_source_url,
    collect_detail_urls_from_html,
    extract_source_external_id,
    normalize_url,
    require_detail_url,
)


DETAIL_10001 = "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html"
DETAIL_10002 = "https://zujuan.xkw.com/gzsx/shijuan/10002p1.html"
DETAIL_10003 = "https://zujuan.xkw.com/gzsx/shijuan/10003p1.html"
REAL_DETAIL_URL = "https://zujuan.xkw.com/11p10001.html"
LIST_1 = "https://zujuan.xkw.com/gzsx/shijuan/?page=1"
LIST_2 = "https://zujuan.xkw.com/gzsx/shijuan/?page=2"
LIST_3 = "https://zujuan.xkw.com/gzsx/shijuan/?page=3"


def _list_html(
    *links: tuple[str, str],
    next_href: str | None = None,
    marker: str = "",
    structure_key: str | None = None,
) -> str:
    anchors = "".join(
        f'<a class="paper-title" href="{href}">{title}</a>' for href, title in links
    )
    next_link = (
        f'<a class="next" rel="next" href="{next_href}">下一页</a>'
        if next_href
        else ""
    )
    return f"""
    <!doctype html>
    <html lang="zh-CN">
      <head><title>高中数学试卷列表</title></head>
      <body><main data-page-structure="{structure_key or marker}"><span>{marker}</span>{anchors}{next_link}</main></body>
    </html>
    """


DETAIL_HTML = """
<!doctype html>
<html lang="zh-CN">
  <head>
    <title>2026 年上海市高考数学模拟试卷 - 组卷网</title>
    <link rel="canonical" href="/11p10001.html?utm_source=test#top">
  </head>
  <body><h1>2026 年上海市高考数学模拟试卷</h1></body>
</html>
"""


class FakeFetcher:
    """按 URL 映射返回预置 HTML 的抓取替身，并记录请求顺序。"""
    def __init__(self, pages: dict[str, str]):
        self.pages = pages
        self.calls: list[str] = []

    async def __call__(self, url: str) -> FetchedHtml:
        self.calls.append(url)
        return FetchedHtml(url=url, html=self.pages[url], status_code=200, headers={})


@pytest.mark.asyncio
async def test_mixed_inputs_follow_real_next_links_and_deduplicate_across_inputs_and_pages():
    """验证混合输入按真实下一页链接翻页，跨输入与跨页去重且只等待一次。"""
    fetcher = FakeFetcher(
        {
            LIST_1: _list_html(
                (DETAIL_10001, "第一套试卷"),
                (DETAIL_10002, "第二套试卷"),
                next_href="?page=2",
                marker="one",
            ),
            LIST_2: _list_html(
                (DETAIL_10002 + "#duplicate", "重复试卷"),
                (DETAIL_10003, "第三套试卷"),
                marker="two",
            ),
        }
    )
    sleeps: list[float] = []

    async def sleeper(seconds: float) -> None:
        sleeps.append(seconds)

    result = await discover_zjw_urls(
        [DETAIL_10001, LIST_1],
        fetch=fetcher,
        sleeper=sleeper,
        random_wait=lambda: 7.0,
    )

    assert result.status is DiscoveryStatus.completed
    assert [paper.canonical_url for paper in result.papers] == [
        DETAIL_10001,
        DETAIL_10002,
        DETAIL_10003,
    ]
    assert result.pages_scanned == 2
    assert fetcher.calls == [LIST_1, LIST_2]
    assert sleeps == [7.0]
    assert result.papers[1].source_title == "第二套试卷"
    assert result.papers[1].discovered_from_url == LIST_1


def test_mixed_classification_preserves_lines_and_marks_duplicates_invalid_and_tracking():
    """验证提交文本的逐行分类保留原文，并标出重复、非法与跟踪参数。"""
    raw = (
        f"  {DETAIL_10001}?utm_source=mail#top  \n"
        f"{LIST_1}\n"
        f"{DETAIL_10001}\n"
        "http://zujuan.xkw.com/gzsx/shijuan/10002p1.html\n"
        "https://127.0.0.1/private"
    )

    classified = classify_submitted_urls(raw)

    assert [item.category for item in classified] == [
        "detail",
        "list",
        "duplicate",
        "invalid",
        "invalid",
    ]
    assert classified[0].raw_line == f"  {DETAIL_10001}?utm_source=mail#top  "
    assert classified[0].canonical_url == DETAIL_10001
    assert classified[2].duplicate_of == 0


@pytest.mark.parametrize(
    "key",
    ["jwt", "id_token", "ACCESS-TOKEN", "refresh_token", "api_key", "key", "secret", "signature", "Auth"],
)
def test_sensitive_query_credentials_are_rejected_in_all_variants(key):
    """验证查询串里各种敏感凭据参数名一律被拒绝。"""
    with pytest.raises(ValueError):
        normalize_url(f"{DETAIL_10001}?{key}=credential&page=2")


def test_query_whitelist_drops_unknown_values_but_keeps_business_pagination():
    """验证查询白名单丢弃未知参数，但保留分页与业务参数。"""
    assert normalize_url(f"{LIST_1}&page=2&type=mock&unknown=drop") == (
        "https://zujuan.xkw.com/gzsx/shijuan/?page=1&page=2&type=mock"
    )


def test_fingerprint_ignores_dynamic_text_when_links_and_pagination_are_stable():
    """验证链接与分页稳定时，页面动态文本不影响指纹。"""
    first = parse_list_page(
        _list_html(
            (DETAIL_10001, "试卷"), next_href="?page=2", marker="10:00", structure_key="same"
        ),
        LIST_1,
    )
    second = parse_list_page(
        _list_html(
            (DETAIL_10001, "试卷"), next_href="?page=2", marker="10:01", structure_key="same"
        ),
        LIST_1,
    )
    assert first.fingerprint == second.fingerprint


def _list_body_html(body: str) -> str:
    return f"""
    <!doctype html>
    <html lang="zh-CN">
      <head><title>高中数学试卷列表</title></head>
      <body>{body}</body>
    </html>
    """


CATEGORY_TAG_AND_TITLE_HTML = _list_body_html(
    """
    <div class="paper-item">
      <a href="/gzsx/shijuan/10001p1.html">一模</a>
      <a class="paper-title" href="/gzsx/shijuan/10001p1.html" title="上海市某校2026年高三第一次模拟数学试卷">上海市某校2026年高三第一次模拟数学试卷</a>
    </div>
    <div class="paper-item">
      <a href="/gzsx/shijuan/10002p1.html">一模</a>
      <a class="paper-title" href="/gzsx/shijuan/10002p1.html" title="上海市另一校2026年高三第一次模拟数学试卷">上海市另一校2026年高三第一次模拟数学试卷</a>
    </div>
    """
)


def test_list_page_prefers_title_attribute_over_leading_category_tag():
    parsed = parse_list_page(CATEGORY_TAG_AND_TITLE_HTML, LIST_1)

    assert [detail.canonical_url for detail in parsed.details] == [
        DETAIL_10001,
        DETAIL_10002,
    ]
    assert [detail.source_url for detail in parsed.details] == [DETAIL_10001, DETAIL_10002]
    assert [detail.source_title for detail in parsed.details] == [
        "上海市某校2026年高三第一次模拟数学试卷",
        "上海市另一校2026年高三第一次模拟数学试卷",
    ]


def test_list_page_prefers_longer_visible_title_for_the_same_paper():
    parsed = parse_list_page(
        _list_body_html(
            """
            <a href="/gzsx/shijuan/10001p1.html">一模</a>
            <a href="/gzsx/shijuan/10001p1.html">上海市某校2026年高三第一次模拟数学试卷</a>
            """
        ),
        LIST_1,
    )

    assert [detail.canonical_url for detail in parsed.details] == [DETAIL_10001]
    assert parsed.details[0].source_title == "上海市某校2026年高三第一次模拟数学试卷"


def test_list_page_uses_title_attribute_when_visible_text_is_truncated():
    parsed = parse_list_page(
        _list_body_html(
            """
            <div class="paper-item">
              <a href="/gzsx/shijuan/10001p1.html" title="上海市某校2026年高三第一次模拟数学试卷"><span>上海市某校2026年高三第一次模拟…</span></a>
            </div>
            """
        ),
        LIST_1,
    )

    assert [detail.source_title for detail in parsed.details] == [
        "上海市某校2026年高三第一次模拟数学试卷"
    ]


@pytest.mark.parametrize("attribute", ["title", "data-title"])
def test_list_page_compares_same_anchor_attribute_and_visible_title(attribute):
    short_attribute = parse_list_page(
        _list_body_html(
            f'<a href="/gzsx/shijuan/10001p1.html" {attribute}="一模">上海市某校2026年高三第一次模拟数学试卷</a>'
        ),
        LIST_1,
    )
    truncated_text = parse_list_page(
        _list_body_html(
            f'<a href="/gzsx/shijuan/10001p1.html" {attribute}="上海市某校2026年高三第一次模拟数学试卷"><span>上海市某校2026年高三第一次模拟…</span></a>'
        ),
        LIST_1,
    )

    assert [detail.canonical_url for detail in short_attribute.details] == [DETAIL_10001]
    assert short_attribute.details[0].source_title == "上海市某校2026年高三第一次模拟数学试卷"
    assert truncated_text.details[0].source_title == "上海市某校2026年高三第一次模拟数学试卷"


def test_list_page_keeps_complete_title_when_later_action_links_repeat_the_url():
    parsed = parse_list_page(
        _list_body_html(
            """
            <div class="paper-item">
              <a class="paper-title" href="/gzsx/shijuan/10001p1.html">上海市某校2026年高三第一次模拟数学试卷</a>
              <a class="btn" href="/gzsx/shijuan/10001p1.html">收藏</a>
              <a class="btn" href="/gzsx/shijuan/10001p1.html" title="加入试题篮">加入试题篮</a>
              <a class="btn" href="/gzsx/shijuan/10001p1.html" title="下载">下载</a>
            </div>
            """
        ),
        LIST_1,
    )

    assert [detail.canonical_url for detail in parsed.details] == [DETAIL_10001]
    assert parsed.details[0].source_title == "上海市某校2026年高三第一次模拟数学试卷"

def test_list_page_lets_longer_visible_title_replace_a_short_title_attribute():
    parsed = parse_list_page(
        _list_body_html(
            """
            <a href="/gzsx/shijuan/10001p1.html" title="一模">一模</a>
            <a class="paper-title" href="/gzsx/shijuan/10001p1.html">上海市某校2026年高三第一次模拟数学试卷</a>
            """
        ),
        LIST_1,
    )

    assert [detail.canonical_url for detail in parsed.details] == [DETAIL_10001]
    assert parsed.details[0].source_title == "上海市某校2026年高三第一次模拟数学试卷"


def test_list_page_ignores_empty_candidates_without_overwriting_titles():
    parsed = parse_list_page(
        _list_body_html(
            """
            <div class="paper-item">
              <a href="/gzsx/shijuan/10001p1.html"></a>
              <a href="/gzsx/shijuan/10001p1.html">上海市某校2026年高三第一次模拟数学试卷</a>
              <a href="/gzsx/shijuan/10002p1.html">   </a>
            </div>
            """
        ),
        LIST_1,
    )

    assert [detail.canonical_url for detail in parsed.details] == [
        DETAIL_10001,
        DETAIL_10002,
    ]
    assert [detail.source_title for detail in parsed.details] == [
        "上海市某校2026年高三第一次模拟数学试卷",
        None,
    ]


@pytest.mark.asyncio
async def test_discovery_uses_full_list_title_for_papers_sharing_a_category_tag():
    result = await discover_zjw_urls(
        [LIST_1],
        fetch=FakeFetcher({LIST_1: CATEGORY_TAG_AND_TITLE_HTML}),
        sleeper=lambda _: None,
    )

    assert [paper.canonical_url for paper in result.papers] == [DETAIL_10001, DETAIL_10002]
    assert [paper.source_title for paper in result.papers] == [
        "上海市某校2026年高三第一次模拟数学试卷",
        "上海市另一校2026年高三第一次模拟数学试卷",
    ]


class SequencedResolver:
    """按调用次序依次返回预置解析结果的解析器替身。"""
    def __init__(self, batches):
        self.batches = batches
        self.calls = 0

    async def resolve(self, hostname, port):
        """返回下一批预置地址，并累计调用次数。"""
        result = self.batches[self.calls]
        self.calls += 1
        return tuple(result)


@pytest.mark.asyncio
async def test_safe_fetcher_rejects_private_dns_and_rebinding_before_connect():
    """验证抓取前拒绝私网地址，并在连接前检出 DNS 重绑定。"""
    private = SafeHtmlFetcher(resolver=SequencedResolver([["127.0.0.1"]]))
    with pytest.raises(ValueError):
        await private(LIST_1)

    resolver = SequencedResolver([["93.184.216.34"], ["127.0.0.1"]])
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            text="<html></html>",
            headers={"content-type": "text/html"},
        )
    )
    fetcher = SafeHtmlFetcher(resolver=resolver, transport=transport)
    await fetcher(LIST_1)
    with pytest.raises(ValueError):
        await fetcher(LIST_1)


def test_url_rules_require_https_exact_host_normalize_path_query_and_external_id():
    """验证 URL 规则要求 https 与精确主机，并规范化路径查询、提取外部编号。"""
    assert normalize_url(
        "HTTPS://ZUJUAN.XKW.COM/gzsx//shijuan/../shijuan/10001p1.html"
        "?b=2&utm_campaign=x&a=1#fragment"
    ) == f"{DETAIL_10001}?a=1&b=2"
    # 真实详情页 URL 形如 /11p<试卷id>.html，external_id 取最后一段数字。
    assert extract_source_external_id(REAL_DETAIL_URL) == "10001"

    with pytest.raises(ValueError):
        normalize_url("http://zujuan.xkw.com/gzsx/shijuan/10001p1.html")
    with pytest.raises(ValueError):
        normalize_url("https://zujuan.com/gzsx/shijuan/10001p1.html")
    with pytest.raises(ValueError):
        normalize_url("https://zujuan.xkw.com:8443/gzsx/shijuan/10001p1.html")


def test_detail_html_parses_title_and_canonical_url():
    """验证详情页解析出标题、规范链接与外部编号。"""
    page = parse_detail_page(DETAIL_HTML, REAL_DETAIL_URL + "?utm_source=input")

    assert page.source_title == "2026 年上海市高考数学模拟试卷"
    assert page.canonical_url == REAL_DETAIL_URL
    assert page.source_external_id == "10001"


@pytest.mark.asyncio
async def test_waits_are_requested_between_pages_using_five_to_ten_second_default(monkeypatch):
    """验证翻页等待使用 5 到 10 秒的默认随机区间。"""
    fetcher = FakeFetcher(
        {
            LIST_1: _list_html(next_href="?page=2", marker="one"),
            LIST_2: _list_html(marker="two"),
        }
    )
    calls: list[tuple[float, float]] = []
    sleeps: list[float] = []

    def fake_uniform(low: float, high: float) -> float:
        calls.append((low, high))
        return 6.5

    async def sleeper(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("app.services.imports.zjw_discovery.random.uniform", fake_uniform)
    await discover_zjw_urls([LIST_1], fetch=fetcher, sleeper=sleeper)

    assert calls == [(5.0, 10.0)]
    assert sleeps == [6.5]


@pytest.mark.asyncio
async def test_three_consecutive_empty_pages_pause_discovery():
    """验证连续三页无结果时暂停发现并记录原因。"""
    fetcher = FakeFetcher(
        {
            LIST_1: _list_html(next_href="?page=2", marker="one"),
            LIST_2: _list_html(next_href="?page=3", marker="two"),
            LIST_3: _list_html(next_href="?page=4", marker="three"),
        }
    )

    result = await discover_zjw_urls(
        [LIST_1], fetch=fetcher, sleeper=lambda _: None, random_wait=lambda: 0
    )

    assert result.status is DiscoveryStatus.paused
    assert result.reason == "consecutive_empty_pages"
    assert result.pages_scanned == 3


@pytest.mark.asyncio
async def test_repeated_fingerprint_and_next_url_cycle_pause_discovery():
    """验证页面指纹重复与下一页链接成环都会暂停发现。"""
    repeated = await discover_zjw_urls(
        [LIST_1],
        fetch=FakeFetcher(
            {
                LIST_1: _list_html((DETAIL_10001, "试卷"), next_href="?page=2"),
                LIST_2: _list_html((DETAIL_10001, "试卷"), next_href="?page=3"),
            }
        ),
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )
    cycle = await discover_zjw_urls(
        [LIST_1],
        fetch=FakeFetcher(
            {
                LIST_1: _list_html(next_href="?page=2", marker="one"),
                LIST_2: _list_html(next_href="?page=1", marker="two"),
            }
        ),
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    assert repeated.status is DiscoveryStatus.paused
    assert repeated.reason == "repeated_page_fingerprint"
    assert repeated.pages_scanned == 2
    assert cycle.status is DiscoveryStatus.paused
    assert cycle.reason == "page_url_cycle"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ("<html><body>请输入验证码后继续访问</body></html>", "captcha_required"),
        ("<html><body>登录已失效，请重新登录</body></html>", "login_required"),
        ("<html><body>访问过于频繁，当前请求已受限</body></html>", "access_restricted"),
    ],
)
async def test_restriction_pages_pause_and_increment_restricted_count(body: str, reason: str):
    """验证验证码、登录失效与限流页面都会暂停发现并累计受限次数。"""
    result = await discover_zjw_urls(
        [LIST_1], fetch=FakeFetcher({LIST_1: body}), sleeper=lambda _: None
    )

    assert result.status is DiscoveryStatus.paused
    assert result.reason == reason
    assert result.restricted_count == 1


@pytest.mark.asyncio
async def test_injected_hard_limits_pause_without_running_real_limits():
    """验证注入的页数与详情数上限生效并暂停，不触发真实限额。"""
    page_limited = await discover_zjw_urls(
        [LIST_1],
        fetch=FakeFetcher(
            {
                LIST_1: _list_html(next_href="?page=2", marker="one"),
                LIST_2: _list_html(next_href="?page=3", marker="two"),
            }
        ),
        sleeper=lambda _: None,
        random_wait=lambda: 0,
        limits=DiscoveryLimits(max_pages=2, max_details=20_000),
    )
    detail_limited = await discover_zjw_urls(
        [LIST_1],
        fetch=FakeFetcher(
            {
                LIST_1: _list_html(
                    (DETAIL_10001, "一"),
                    (DETAIL_10002, "二"),
                    (DETAIL_10003, "三"),
                )
            }
        ),
        sleeper=lambda _: None,
        limits=DiscoveryLimits(max_pages=1_000, max_details=2),
    )

    assert page_limited.reason == "page_limit_reached"
    assert page_limited.pages_scanned == 2
    assert detail_limited.reason == "detail_limit_reached"
    assert len(detail_limited.papers) == 2


@pytest.mark.asyncio
async def test_cancel_flag_is_checked_before_each_page():
    """验证每页抓取前检查取消标志，取消后不再请求下一页。"""
    checks = 0

    async def cancelled() -> bool:
        nonlocal checks
        checks += 1
        return checks >= 2

    fetcher = FakeFetcher(
        {LIST_1: _list_html(next_href="?page=2", marker="one")}
    )
    result = await discover_zjw_urls(
        [LIST_1],
        fetch=fetcher,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
        cancel_requested=cancelled,
    )

    assert result.status is DiscoveryStatus.cancelled
    assert result.reason == "cancel_requested"
    assert fetcher.calls == [LIST_1]


@pytest.mark.asyncio
async def test_no_next_link_completes_and_auto_paginate_false_stops_after_first_page():
    """验证无下一页时正常完成，关闭自动翻页时只抓第一页。"""
    completed = await discover_zjw_urls(
        [LIST_1],
        fetch=FakeFetcher({LIST_1: _list_html((DETAIL_10001, "一"))}),
        sleeper=lambda _: None,
    )
    first_only_fetcher = FakeFetcher(
        {LIST_1: _list_html((DETAIL_10001, "一"), next_href="?page=2")}
    )
    first_only = await discover_zjw_urls(
        [LIST_1],
        fetch=first_only_fetcher,
        auto_paginate=False,
        sleeper=lambda _: None,
    )

    assert completed.status is DiscoveryStatus.completed
    assert first_only.status is DiscoveryStatus.completed
    assert first_only_fetcher.calls == [LIST_1]


@pytest.mark.asyncio
async def test_independent_list_inputs_share_global_serial_wait():
    """验证多个列表输入共用全局串行等待，只等待一次。"""
    fetcher = FakeFetcher(
        {
            LIST_1: _list_html((DETAIL_10001, "一"), marker="one"),
            LIST_2: _list_html((DETAIL_10002, "二"), marker="two"),
        }
    )
    sleeps: list[float] = []

    await discover_zjw_urls(
        [LIST_1, LIST_2],
        fetch=fetcher,
        sleeper=lambda seconds: sleeps.append(seconds),
        random_wait=lambda: 6,
    )

    assert fetcher.calls == [LIST_1, LIST_2]
    assert sleeps == [6]


@pytest.mark.asyncio
async def test_safe_fetcher_blocks_ssrf_unsafe_redirect_timeout_and_decompression_bomb():
    """验证抓取器拦截 SSRF、不安全跳转、超时与解压炸弹，且不发送凭据头。"""
    seen_headers: list[httpx.Headers] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers)
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"location": "https://127.0.0.1/private"})
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(
            200,
            content=gzip.compress(b"x" * 10_000),
            headers={"content-encoding": "gzip", "content-type": "text/html"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    fetcher = SafeHtmlFetcher(client=client, max_response_bytes=512, timeout_seconds=0.01)
    try:
        with pytest.raises(ValueError):
            await fetcher("https://127.0.0.1/private")
        with pytest.raises(UnsafeRedirect):
            await fetcher("https://zujuan.xkw.com/redirect")
        with pytest.raises(httpx.TimeoutException):
            await fetcher("https://zujuan.xkw.com/timeout")
        with pytest.raises(ResponseTooLarge):
            await fetcher("https://zujuan.xkw.com/large")
    finally:
        await client.aclose()

    assert seen_headers
    assert all("user-agent" in headers for headers in seen_headers)
    assert all("cookie" not in headers and "authorization" not in headers for headers in seen_headers)


@pytest.mark.asyncio
async def test_safe_fetcher_rejects_redirects_without_replaying_cookies():
    """验证跳转被拒绝，且不会把 cookie 重放到新地址。"""
    second_request_headers: httpx.Headers | None = None

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal second_request_headers
        if request.url.path == "/start":
            return httpx.Response(
                302,
                headers={
                    "location": "https://zujuan.xkw.com/final",
                    "set-cookie": "session=secret; Path=/; Secure",
                },
            )
        second_request_headers = request.headers
        return httpx.Response(
            200,
            text="<html><body>ok</body></html>",
            headers={"content-type": "text/html; charset=utf-8"},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    try:
        with pytest.raises(UnsafeRedirect):
            await SafeHtmlFetcher(client=client)("https://zujuan.xkw.com/start")
    finally:
        await client.aclose()

    assert second_request_headers is None


REAL_LIST_1 = "https://zujuan.xkw.com/gzsx/shijuan/bk/t12a320000"
REAL_LIST_2 = "https://zujuan.xkw.com/gzsx/shijuan/bk/t12a320000p2/"
REAL_LIST_3 = "https://zujuan.xkw.com/gzsx/shijuan/bk/t12a320000p3/"
# 组卷网真实分页控件：无文本锚点，语义在 title/data-type/class 上。
REAL_NEXT_ANCHOR = (
    '<a title="下一页" data-type="nextPage" href="{href}" class="pager-item next-page"></a>'
)
REAL_DISABLED_NEXT_ANCHOR = (
    '<a data-type="nextPage" class="pager-item next-page disabled" title="下一页"></a>'
)


def _real_pager_html(
    *links: tuple[str, str],
    next_anchor: str = "",
    page_numbers: tuple[str, ...] = (),
) -> str:
    anchors = "".join(
        f'<a class="paper-title" href="{href}">{title}</a>' for href, title in links
    )
    numbers = "".join(
        f'<a data-type="switchPage" class="pager-item page-num" href="{href}"> {index}</a>'
        for index, href in enumerate(page_numbers, start=1)
    )
    return f"""
    <!doctype html>
    <html lang="zh-CN">
      <head><title>高中数学试卷列表</title></head>
      <body><main>{anchors}
        <div class="tk-pager" data-sum="27" data-size="10">{numbers}{next_anchor}</div>
      </main></body>
    </html>
    """


def test_real_zjw_pager_next_anchor_is_parsed_as_next_page():
    parsed = parse_list_page(
        _real_pager_html(
            (DETAIL_10001, "第一套试卷"),
            next_anchor=REAL_NEXT_ANCHOR.format(href="/gzsx/shijuan/bk/t12a320000p2/"),
            page_numbers=(REAL_LIST_1, REAL_LIST_2, REAL_LIST_3),
        ),
        REAL_LIST_1,
    )

    assert parsed.next_url == REAL_LIST_2


@pytest.mark.parametrize(
    "next_anchor",
    [
        pytest.param(REAL_DISABLED_NEXT_ANCHOR, id="last_page_without_href"),
        pytest.param(
            '<a data-type="nextPage" class="pager-item next-page" href="javascript:"></a>',
            id="javascript_placeholder",
        ),
        pytest.param(
            '<a data-type="nextPage" class="pager-item next-page" href="#"></a>',
            id="fragment_placeholder",
        ),
    ],
)
def test_real_zjw_pager_placeholder_next_anchors_are_not_followed(next_anchor):
    parsed = parse_list_page(
        _real_pager_html((DETAIL_10001, "第一套试卷"), next_anchor=next_anchor),
        REAL_LIST_1,
    )

    assert parsed.next_url is None


def test_decorated_next_page_label_is_recognized():
    parsed = parse_list_page(
        _real_pager_html(
            (DETAIL_10001, "第一套试卷"),
            next_anchor=f'<a href="{REAL_LIST_2}">下一页 »</a>',
        ),
        REAL_LIST_1,
    )

    assert parsed.next_url == REAL_LIST_2


@pytest.mark.asyncio
async def test_discovery_follows_real_zjw_pager_until_last_page():
    fetcher = FakeFetcher(
        {
            REAL_LIST_1: _real_pager_html(
                (DETAIL_10001, "第一套试卷"),
                next_anchor=REAL_NEXT_ANCHOR.format(href="/gzsx/shijuan/bk/t12a320000p2/"),
            ),
            REAL_LIST_2: _real_pager_html(
                (DETAIL_10002, "第二套试卷"),
                next_anchor=REAL_DISABLED_NEXT_ANCHOR,
            ),
        }
    )

    result = await discover_zjw_urls(
        [REAL_LIST_1], fetch=fetcher, sleeper=lambda _: None, random_wait=lambda: 0
    )

    assert fetcher.calls == [REAL_LIST_1, REAL_LIST_2]
    assert result.status is DiscoveryStatus.completed
    assert result.pages_scanned == 2
    assert [paper.canonical_url for paper in result.papers] == [DETAIL_10001, DETAIL_10002]


def test_list_page_excludes_floating_paper_cart_and_keeps_outer_pagination():
    """验证主列表存在时仅提取主列表试卷，排除右侧悬浮试卷篮，并保留外层分页链接。"""
    html = _list_body_html(
        """
        <section class="exam-box">
          <ul class="exam-list">
            <li>
              <a class="paper-title" href="/gzsx/shijuan/10001p1.html" title="2025年上海市高三数学一模试卷">2025年上海市高三数学一模试卷</a>
            </li>
            <li>
              <a class="paper-title" href="/gzsx/shijuan/10002p1.html" title="2025年上海市高三数学二模试卷">2025年上海市高三数学二模试卷</a>
            </li>
          </ul>
          <div class="tk-pager">
            <a title="下一页" data-type="nextPage" href="/gzsx/shijuan/bk/t12a320000p2/" class="pager-item next-page"></a>
          </div>
        </section>
        <div class="paper-cart">
          <div class="paper-list">
            <ul class="list-box">
              <li>
                <a class="paper-title" href="/gzsx/shijuan/10003p1.html" title="外省默认推荐试卷篮试卷">外省默认推荐试卷篮试卷</a>
              </li>
            </ul>
          </div>
        </div>
        """
    )

    parsed = parse_list_page(html, REAL_LIST_1)

    assert [detail.canonical_url for detail in parsed.details] == [
        DETAIL_10001,
        DETAIL_10002,
    ]
    assert [detail.source_title for detail in parsed.details] == [
        "2025年上海市高三数学一模试卷",
        "2025年上海市高三数学二模试卷",
    ]
    assert parsed.next_url == REAL_LIST_2

    # 试卷篮内容变化不应影响主列表页面指纹
    altered_cart_html = html.replace("10003p1.html", "10099p1.html")
    assert parse_list_page(altered_cart_html, REAL_LIST_1).fingerprint == parsed.fingerprint


def test_list_page_fallback_excludes_paper_cart_when_no_exam_list_container():
    """验证无显式主列表容器回退整页解析时，仍排除 div.paper-cart 内的非目标试卷。"""
    html = _list_body_html(
        """
        <main>
          <a class="paper-title" href="/gzsx/shijuan/10001p1.html">主列表试卷</a>
          <a class="next" rel="next" href="?page=2">下一页</a>
        </main>
        <div class="paper-cart">
          <ul class="list-box">
            <li><a href="/gzsx/shijuan/10003p1.html">试卷篮推荐试卷</a></li>
          </ul>
        </div>
        """
    )

    parsed = parse_list_page(html, LIST_1)

    assert [detail.canonical_url for detail in parsed.details] == [DETAIL_10001]
    assert parsed.next_url == LIST_2


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def test_load_fake_collector_report_normalizes_discovered_urls():
    """校验读取采集器报告并归一化发现的详情链接与受阻输入。"""
    report = load_collector_report(FIXTURE_DIR / "collector" / "export-report.json")

    assert report.source == "fake_collector"
    assert report.network_access is False
    assert report.discovered_detail_urls == [
        "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        "https://zujuan.xkw.com/gzsx/shijuan/10002p1.html",
        "https://zujuan.xkw.com/gzsx/shijuan/10003p1.html",
    ]
    assert [item.blocked_reason for item in report.blocked_inputs] == [
        "login_required",
        "captcha_required",
    ]


def test_write_skip_file_normalizes_dedupes_and_ignores_unsupported(tmp_path):
    """校验跳过文件会归一化、去重并忽略不支持的条目。"""
    target = tmp_path / "skip.txt"
    count = write_skip_file(
        target,
        [
            "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html#top",
            "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
            "https://example.com/bad.html",
        ],
    )

    assert count == 1
    assert target.read_text(encoding="utf-8") == (
        "https://zujuan.xkw.com/gzsx/shijuan/10001p1.html\n"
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
