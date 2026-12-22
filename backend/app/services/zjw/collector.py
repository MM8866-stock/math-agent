"""Safe HTTP and HTML parsing primitives for ZJW collection."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any, Literal
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup
from bs4.element import Tag
import httpx

from app.services.zjw import source_gate

from app.services.safe_http import (
    PinnedAsyncHTTPTransport,
    PublicResolver,
    SystemPublicResolver,
    resolve_public_https_target,
)

from app.services.zjw.javascript_challenge import (
    JavaScriptChallengeResult,
    JavaScriptChallengeRunner,
    ZjwOfflineJavaScriptChallengeRunner,
    resolve_javascript_challenge,
)
from app.services.zjw.restrictions import RESTRICTED_STATUS_REASONS, restriction_reason_from_html
from app.services.zjw.session_cookies import BROWSER_USER_AGENT, PageCookies, clear_shared_challenge_cookies
from app.services.zjw.url_rules import (
    UnsupportedSourceUrl,
    classify_source_url,
    extract_source_external_id,
    make_collector_detail_url,
    normalize_url,
    require_detail_url,
)


logger = logging.getLogger(__name__)

DEFAULT_USER_AGENT = BROWSER_USER_AGENT
_MAX_CHALLENGE_HOPS = 2
DEFAULT_TIMEOUT_SECONDS = 20.0
DEFAULT_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MIN_CHALLENGE_RETRY_INTERVAL_SECONDS = 10.0
CHALLENGE_CLEANUP_RESERVE_SECONDS = 2.0


class CollectorFetchError(RuntimeError):
    """Base failure for bounded source HTML fetching."""


class UnsafeRedirect(CollectorFetchError):
    """A redirect attempted to leave the approved HTTPS host."""


class ResponseTooLarge(CollectorFetchError):
    """The decompressed response exceeded the configured byte budget."""


class UnexpectedContentType(CollectorFetchError):
    """The source response is not HTML."""


@dataclass(frozen=True)
class FetchedHtml:
    """One safely fetched HTML response."""

    url: str = field(repr=False)
    html: str = field(repr=False)
    status_code: int
    headers: dict[str, str] = field(repr=False)
    restriction_reason: str | None = None


@dataclass(frozen=True)
class CollectedDetail:
    """One canonical detail URL parsed from a list page."""

    source_url: str
    canonical_url: str
    source_external_id: str | None
    source_title: str | None


@dataclass(frozen=True)
class ParsedListPage:
    """List-page parsing result used by serialized discovery."""

    details: tuple[CollectedDetail, ...]
    next_url: str | None
    fingerprint: str
    restriction_reason: str | None


@dataclass(frozen=True)
class ParsedDetailPage:
    """Identity and source info fields available from a detail-page HTML document."""

    source_url: str
    canonical_url: str
    source_external_id: str | None
    source_title: str | None
    province: str | None = None
    grade: str | None = None
    exam_type: str | None = None
    info_date: str | None = None


class SafeHtmlFetcher:
    """Fetch approved ZJW HTML with redirect, timeout and size bounds."""

    def __init__(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        resolver: PublicResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        user_agent: str = DEFAULT_USER_AGENT,
        challenge_runner: JavaScriptChallengeRunner | None = None,
    ) -> None:
        self._client = client
        self._resolver = resolver or SystemPublicResolver()
        self._transport = transport
        self._total_timeout = timeout_seconds
        self._timeout = httpx.Timeout(timeout_seconds)
        self._max_response_bytes = max_response_bytes
        self._headers = {
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "identity",
            "User-Agent": user_agent,
        }
        self._challenge_runner = (
            challenge_runner
            if challenge_runner is not None
            else ZjwOfflineJavaScriptChallengeRunner()
        )

    async def __call__(self, url: str) -> FetchedHtml:
        normalized = normalize_url(url)
        async with source_gate.page_timeout(self._total_timeout) as deadline:
            return await self._fetch_with_client(normalized, deadline=deadline)

    async def _fetch_with_client(
        self, url: str, *, deadline: float, session: PageCookies | None = None,
        retry: Callable[[float], Awaitable[None]] | None = None,
    ) -> FetchedHtml:
        session = session or PageCookies()
        if self._client is not None:
            return await self._fetch(self._client, url, deadline=deadline, session=session, retry=retry)
        target = await resolve_public_https_target(
            url,
            resolver=self._resolver,
            approved_hosts={"zujuan.xkw.com"},
        )
        transport = self._transport or PinnedAsyncHTTPTransport(target)
        async with httpx.AsyncClient(
            transport=transport,
            timeout=self._timeout,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            return await self._fetch(client, url, deadline=deadline, session=session, retry=retry)

    async def _fetch(
        self, client: httpx.AsyncClient, url: str, *, deadline: float, session: PageCookies,
        retry: Callable[[float], Awaitable[None]] | None,
    ) -> FetchedHtml:
        loop = asyncio.get_running_loop()
        for hop in range(_MAX_CHALLENGE_HOPS + 1):
            started = loop.time()
            response = await self._fetch_once(client, url, session=session)
            text = BeautifulSoup(response.html, "html.parser").get_text(" ", strip=True)
            reason = restriction_reason_from_html(text, response.html)
            if reason is None:
                session.publish()
                return response
            if session.share:
                clear_shared_challenge_cookies()
            if reason != "javascript_challenge" or hop == _MAX_CHALLENGE_HOPS:
                logger.warning("ZJW page restricted reason=%s hops=%d", reason, hop)
                return replace(response, restriction_reason=reason)

            # 为取消后的离线进程清理留出预算。所有跳转始终使用同一目标和已钉扎连接。
            budget = source_gate.page_deadline(deadline) - CHALLENGE_CLEANUP_RESERVE_SECONDS - loop.time()
            try:
                if budget <= 0:
                    raise TimeoutError
                result = await asyncio.wait_for(
                    resolve_javascript_challenge(
                        self._challenge_runner, url=url, html=response.html, user_agent=self._headers["User-Agent"],
                    ),
                    timeout=budget,
                )
            except TimeoutError:
                result = JavaScriptChallengeResult((), timed_out=True)
            if isinstance(result, JavaScriptChallengeResult) and result.timed_out:
                logger.warning("ZJW page challenge_runner_timeout")
                return replace(response, restriction_reason="challenge_runner_timeout")
            if not session.accept_script(result, urlsplit(url).path or "/"):
                logger.warning("ZJW page challenge_runner_empty")
                return replace(response, restriction_reason=reason)
            logger.info("ZJW page challenge retry hop=%d", hop + 1)
            if retry is not None:
                await retry(MIN_CHALLENGE_RETRY_INTERVAL_SECONDS)
            else:
                retry_at = started + MIN_CHALLENGE_RETRY_INTERVAL_SECONDS
                if retry_at >= deadline:
                    logger.warning("ZJW page challenge retry deadline exceeded")
                    return replace(response, restriction_reason=reason)
                await asyncio.sleep(max(0, retry_at - loop.time()))
        raise AssertionError("unreachable challenge loop")

    async def _fetch_once(
        self, client: httpx.AsyncClient, url: str, *, session: PageCookies,
    ) -> FetchedHtml:
        request_headers = dict(self._headers)
        path = urlsplit(url).path or "/"
        if cookie_header := session.header(path):
            request_headers["Cookie"] = cookie_header
        client.cookies.clear()
        try:
            async with source_gate.request_slot("page"), client.stream(
                "GET",
                url,
                auth=None,
                headers=request_headers,
                timeout=self._timeout,
                follow_redirects=False,
            ) as response:
                if response.is_redirect:
                    raise UnsafeRedirect("redirects_are_not_allowed")

                if response.status_code in RESTRICTED_STATUS_REASONS:
                    source_gate.pause(response.headers.get("retry-after"))
                response.raise_for_status()
                content_type = response.headers.get("content-type", "text/html").lower()
                if "html" not in content_type:
                    raise UnexpectedContentType(content_type)
                content_encoding = response.headers.get(
                    "content-encoding", "identity"
                ).lower()
                if content_encoding not in {"", "identity"}:
                    raise ResponseTooLarge("compressed_responses_are_rejected")
                content_length = response.headers.get("content-length")
                if content_length:
                    try:
                        declared_length = int(content_length)
                    except ValueError as exc:
                        raise CollectorFetchError("invalid_content_length") from exc
                    if declared_length > self._max_response_bytes:
                        raise ResponseTooLarge("content_length_exceeded")

                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self._max_response_bytes:
                        raise ResponseTooLarge("decompressed_body_exceeded")
                encoding = response.encoding or "utf-8"
                session.accept(response.headers.get_list("set-cookie"), path)
                return FetchedHtml(
                    url=url,
                    html=bytes(body).decode(encoding, errors="replace"),
                    status_code=response.status_code,
                    headers={key.lower(): value for key, value in response.headers.items() if key.lower() != "set-cookie"},
                )
        finally:
            client.cookies.clear()


_MAIN_LIST_CONTAINERS = (
    "section.exam-box ul.exam-list",
    "section.exam-box",
    "ul.exam-list",
)
_EXCLUDED_LIST_WIDGET_SELECTORS = ("div.paper-cart", ".paper-cart")


def _excluded_list_widget_nodes(soup: BeautifulSoup) -> set[int]:
    """定位右侧试卷篮等非主列表悬浮挂件容器，避免混入主列表试卷。"""

    return {
        id(node)
        for selector in _EXCLUDED_LIST_WIDGET_SELECTORS
        for node in soup.select(selector)
        if isinstance(node, Tag)
    }


def _is_in_excluded_widget(node: Tag, excluded_ids: set[int]) -> bool:
    if not excluded_ids:
        return False
    return id(node) in excluded_ids or any(
        id(parent) in excluded_ids for parent in node.parents if isinstance(parent, Tag)
    )


def _list_detail_anchors(soup: BeautifulSoup, excluded_ids: set[int]) -> list[Tag]:
    """优先仅从主列表容器提取链接；无明确主列表容器时回退整页但显式排除挂件区域。"""

    for selector in _MAIN_LIST_CONTAINERS:
        containers = [
            node
            for node in soup.select(selector)
            if isinstance(node, Tag) and not _is_in_excluded_widget(node, excluded_ids)
        ]
        if containers:
            return [
                anchor
                for container in containers
                for anchor in container.select("a[href]")
                if isinstance(anchor, Tag)
                and not _is_in_excluded_widget(anchor, excluded_ids)
            ]
    return [
        anchor
        for anchor in soup.select("a[href]")
        if isinstance(anchor, Tag) and not _is_in_excluded_widget(anchor, excluded_ids)
    ]


def parse_list_page(html: str, page_url: str) -> ParsedListPage:
    """Parse details, real next link, fingerprint and restriction markers.

    Every canonical detail URL keeps its first-seen order; when one paper is
    linked several times, the most reliable title among its anchors wins.
    """

    soup = BeautifulSoup(html, "html.parser")
    excluded_ids = _excluded_list_widget_nodes(soup)
    restriction_reason = _restriction_reason(soup)
    if restriction_reason:
        return ParsedListPage(
            details=(),
            next_url=None,
            fingerprint=_page_fingerprint(soup, (), excluded_ids=excluded_ids),
            restriction_reason=restriction_reason,
        )
    details: list[CollectedDetail] = []
    positions: dict[str, int] = {}
    title_ranks: list[tuple[int, int] | None] = []
    for anchor in _list_detail_anchors(soup, excluded_ids):
        href = urljoin(page_url, str(anchor.get("href") or ""))
        try:
            classification = make_collector_detail_url(href)
        except UnsupportedSourceUrl:
            continue
        canonical = classification.normalized_url
        if not canonical:
            continue
        candidate = _list_anchor_title(anchor)
        position = positions.get(canonical)
        if position is None:
            positions[canonical] = len(details)
            title_ranks.append(candidate[0] if candidate else None)
            details.append(
                CollectedDetail(
                    source_url=canonical,
                    canonical_url=canonical,
                    source_external_id=extract_source_external_id(canonical),
                    source_title=candidate[1] if candidate else None,
                )
            )
            continue
        if candidate is None:
            continue
        current_rank = title_ranks[position]
        if current_rank is not None and not _list_title_is_better(
            candidate[0], current_rank
        ):
            continue
        title_ranks[position] = candidate[0]
        details[position] = replace(details[position], source_title=candidate[1])
    next_url = _next_page_url(soup, page_url, excluded_ids=excluded_ids)
    return ParsedListPage(
        details=tuple(details),
        next_url=next_url,
        fingerprint=_page_fingerprint(soup, details, excluded_ids=excluded_ids),
        restriction_reason=None,
    )


def _parse_detail_info_list(soup: BeautifulSoup) -> tuple[str | None, str | None, str | None, str | None]:
    """从组卷网详情页 `.info-list` 提取省份、年级、试卷类型与发布日期。"""
    container = soup.select_one(".info-list")
    if container is None:
        return None, None, None, None
    values: list[str] = []
    for item in container.select(".item"):
        text = item.get_text(" ", strip=True)
        if text:
            values.append(text)
        if len(values) >= 4:
            break
    province = values[0] if len(values) >= 1 and len(values[0]) <= 16 and "：" not in values[0] else None
    grade = values[1] if len(values) >= 2 and any(g in values[1] for g in ("高", "初", "小")) else None
    exam_type = values[2] if len(values) >= 3 and len(values[2]) <= 24 and not re.match(r"^\d{4}[/-]", values[2]) else None
    info_date = next((v for v in values if re.match(r"^\d{4}[/-]\d{1,2}[/-]\d{1,2}$", v)), None)
    return province, grade, exam_type, info_date


def parse_detail_page(html: str, source_url: str) -> ParsedDetailPage:
    """Parse title, info metadata, and canonical identity from a detail-page document."""

    normalized_source = require_detail_url(source_url).normalized_url
    if normalized_source is None:
        raise UnsupportedSourceUrl("UNSUPPORTED_INPUT_URL_TYPE", "详情页 URL 无法规范化")
    soup = BeautifulSoup(html, "html.parser")
    canonical = normalized_source
    canonical_link = soup.select_one('link[rel="canonical"][href]')
    if isinstance(canonical_link, Tag):
        candidate = urljoin(normalized_source, str(canonical_link.get("href") or ""))
        canonical = require_detail_url(candidate).normalized_url or normalized_source
    heading = soup.select_one("h1")
    title = _clean_title(heading.get_text(" ", strip=True)) if isinstance(heading, Tag) else None
    if not title and soup.title:
        title = _clean_title(soup.title.get_text(" ", strip=True))
    province, grade, exam_type, info_date = _parse_detail_info_list(soup)
    return ParsedDetailPage(
        source_url=normalized_source,
        canonical_url=canonical,
        source_external_id=extract_source_external_id(canonical),
        source_title=title,
        province=province,
        grade=grade,
        exam_type=exam_type,
        info_date=info_date,
    )


NEXT_PAGE_LINK_LABELS = frozenset({"下一页", "下页", "下一頁"})
# 组卷网列表页的分页控件是 JS 驱动的空文本锚点（title/data-type 承载语义），
# 因此除标准 rel/class 外，还要认它自己的 next-page 标记。
NEXT_PAGE_LINK_SELECTOR = (
    'a[rel~="next"][href], a.next[href], a.page-next[href],'
    ' a.next-page[href], a[data-type="nextPage"][href]'
)
NON_NAVIGATIONAL_HREF_PREFIXES = ("#", "javascript:")


def _next_page_url(
    soup: BeautifulSoup,
    page_url: str,
    *,
    excluded_ids: set[int] | None = None,
) -> str | None:
    excluded = _excluded_list_widget_nodes(soup) if excluded_ids is None else excluded_ids
    candidates = [
        anchor
        for anchor in soup.select(NEXT_PAGE_LINK_SELECTOR)
        if isinstance(anchor, Tag) and not _is_in_excluded_widget(anchor, excluded)
    ]
    candidates.extend(
        anchor
        for anchor in soup.select("a[href]")
        if isinstance(anchor, Tag)
        and not _is_in_excluded_widget(anchor, excluded)
        and _next_page_label(anchor) in NEXT_PAGE_LINK_LABELS
    )
    for anchor in candidates:
        classes = {str(value).lower() for value in anchor.get("class", [])}
        if "disabled" in classes or anchor.get("aria-disabled") == "true":
            continue
        raw_href = str(anchor.get("href") or "").strip()
        if not raw_href or raw_href.lower().startswith(NON_NAVIGATIONAL_HREF_PREFIXES):
            # 末页/空结果的分页锚点保留 href 占位，不能当成真实下一页。
            continue
        candidate = urljoin(page_url, raw_href)
        try:
            normalized = normalize_url(candidate)
        except UnsupportedSourceUrl as exc:
            raise UnsafeRedirect("next_link_to_unapproved_host") from exc
        classification = classify_source_url(normalized)
        if not classification.accepted or classification.page_type != "list":
            raise UnsafeRedirect("next_link_is_not_an_approved_list_page")
        return normalized
    return None


def _next_page_label(anchor: Tag) -> str | None:
    """取锚点的可见文本或 title 作为分页标签，忽略箭头等装饰字符。"""

    for raw in (anchor.get_text(" ", strip=True), anchor.get("title")):
        if not isinstance(raw, str):
            continue
        label = re.sub(r"[\s»>›→]+", "", raw)
        if label:
            return label
    return None


def _restriction_reason(soup: BeautifulSoup) -> str | None:
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True))
    return restriction_reason_from_html(text, str(soup))


def _page_fingerprint(
    soup: BeautifulSoup,
    details: tuple[CollectedDetail, ...] | list[CollectedDetail],
    *,
    excluded_ids: set[int] | None = None,
) -> str:
    excluded = _excluded_list_widget_nodes(soup) if excluded_ids is None else excluded_ids
    identities = sorted({detail.canonical_url for detail in details})
    pagination = sorted(
        " ".join(sorted(str(value) for value in anchor.get("class", [])))
        for anchor in soup.select("a[href]")
        if isinstance(anchor, Tag)
        and not _is_in_excluded_widget(anchor, excluded)
        and (anchor.get("rel") or "page" in " ".join(anchor.get("class", [])).lower())
    )
    structure = sorted(
        str(node.get("data-page-structure") or "")
        for node in soup.select("[data-page-structure]")
        if isinstance(node, Tag) and not _is_in_excluded_widget(node, excluded)
    )
    payload = (
        f"{'|'.join(identities)}\n{'|'.join(pagination)}\n{'|'.join(structure)}"
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _clean_title(value: str | None) -> str | None:
    if not value:
        return None
    title = re.sub(r"\s+", " ", value).strip()
    title = re.sub(r"\s*[-_|]\s*组卷网.*$", "", title).strip()
    return title[:512] or None


_LIST_TITLE_ATTRIBUTES = ("title", "data-title")


def _list_anchor_title(anchor: Tag) -> tuple[tuple[int, int], str] | None:
    """Rank one list anchor's title evidence for its detail URL.

    A ``title``-like attribute and the visible text are compared with the same
    rule used across anchors: the attribute wins ties and longer titles, but a
    short attribute cannot hide a longer visible title. Anchors without usable
    title evidence return ``None`` and never overwrite a title already selected
    for the same canonical URL.
    """

    candidates: list[tuple[tuple[int, int], str]] = []
    for attribute in _LIST_TITLE_ATTRIBUTES:
        raw = anchor.get(attribute)
        if not isinstance(raw, str):
            continue
        title = _clean_title(raw)
        if title:
            candidates.append(((2, len(title)), title))
    text = _clean_title(anchor.get_text(" ", strip=True))
    if text:
        candidates.append(((1, len(text)), text))
    if not candidates:
        return None
    best = candidates[0]
    for candidate in candidates[1:]:
        if _list_title_is_better(candidate[0], best[0]):
            best = candidate
    return best


def _list_title_is_better(candidate: tuple[int, int], current: tuple[int, int]) -> bool:
    """Return whether a new candidate title should replace the current one.

    Attribute titles outrank visible text, but a shorter candidate never
    replaces a longer title, so trailing action or tooltip links cannot
    downgrade an already selected complete title.
    """

    candidate_tier, candidate_length = candidate
    current_tier, current_length = current
    if candidate_length < current_length:
        return False
    return candidate_tier > current_tier or candidate_length > current_length


CollectorInputStatus = Literal["discovered", "blocked", "failed", "skipped"]


@dataclass(frozen=True)
class CollectorInputReport:
    """One input item from a collector report."""

    submitted_url: str
    page_type: str
    status: CollectorInputStatus
    discovered_urls: list[str] = field(default_factory=list)
    blocked_reason: str | None = None
    error_message: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CollectorReport:
    """Parsed collector report."""

    source: str
    network_access: bool
    inputs: list[CollectorInputReport]
    saved_files: list[str]
    raw: dict[str, Any]

    @property
    def discovered_detail_urls(self) -> list[str]:
        """Return discovered detail URLs in report order without duplicates."""

        seen: set[str] = set()
        urls: list[str] = []
        for item in self.inputs:
            for url in item.discovered_urls:
                if url in seen:
                    continue
                seen.add(url)
                urls.append(url)
        return urls

    @property
    def blocked_inputs(self) -> list[CollectorInputReport]:
        """Return inputs blocked by login/captcha/paywall/access limits."""

        return [item for item in self.inputs if item.status == "blocked"]


def load_collector_report(path: str | Path) -> CollectorReport:
    """Read and validate a collector ``export-report.json`` file."""

    report_path = Path(path)
    data = json.loads(report_path.read_text(encoding="utf-8"))
    inputs = [_parse_input(item) for item in data.get("inputs", [])]
    saved_files = [str(item) for item in data.get("saved_files", [])]
    return CollectorReport(
        source=str(data.get("source") or "unknown"),
        network_access=bool(data.get("network_access")),
        inputs=inputs,
        saved_files=saved_files,
        raw=data,
    )


def normalize_skip_urls(urls: list[str]) -> list[str]:
    """Normalize URLs for a collector skip file, ignoring unsupported entries."""

    normalized: list[str] = []
    seen: set[str] = set()
    for url in urls:
        try:
            value = normalize_url(url)
        except UnsupportedSourceUrl:
            continue
        if value in seen:
            continue
        seen.add(value)
        normalized.append(value)
    return normalized


def write_skip_file(path: str | Path, urls: list[str]) -> int:
    """Write normalized skip URLs, one URL per line."""

    normalized = normalize_skip_urls(urls)
    skip_path = Path(path)
    skip_path.parent.mkdir(parents=True, exist_ok=True)
    skip_path.write_text("\n".join(normalized) + ("\n" if normalized else ""), encoding="utf-8")
    return len(normalized)


def _parse_input(item: dict[str, Any]) -> CollectorInputReport:
    discovered_urls = []
    for raw_url in item.get("discovered_urls", []) or []:
        try:
            classification = make_collector_detail_url(str(raw_url))
        except UnsupportedSourceUrl:
            continue
        if classification.normalized_url:
            discovered_urls.append(classification.normalized_url)

    status = str(item.get("status") or "failed")
    if status not in {"discovered", "blocked", "failed", "skipped"}:
        status = "failed"
    return CollectorInputReport(
        submitted_url=str(item.get("submitted_url") or ""),
        page_type=str(item.get("page_type") or "unknown"),
        status=status,  # type: ignore[arg-type]
        discovered_urls=discovered_urls,
        blocked_reason=item.get("blocked_reason"),
        error_message=item.get("error_message"),
        raw=item,
    )
