"""Mixed ZJW URL classification and serialized list discovery."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
import enum
import random
from typing import Literal

import httpx

from app.services.zjw.collector import (
    CollectorFetchError,
    FetchedHtml,
    UnsafeRedirect,
    parse_list_page,
)
from app.services.zjw.restrictions import RESTRICTED_STATUS_REASONS
from app.services.zjw.url_rules import (
    UrlClassification,
    classify_source_url,
    extract_source_external_id,
)


InputCategory = Literal["detail", "list", "duplicate", "invalid"]
FetchHtml = Callable[[str], Awaitable[FetchedHtml]]
Sleeper = Callable[[float], Awaitable[None] | None]
CancelCheck = Callable[[], Awaitable[bool] | bool]


class DiscoveryStatus(str, enum.Enum):
    """卷网列表发现任务的终态枚举。"""
    completed = "completed"
    paused = "paused"
    failed = "failed"
    cancelled = "cancelled"


@dataclass(frozen=True)
class DiscoveryLimits:
    """发现任务的页数与详情数量上限。"""
    max_pages: int = 1_000
    max_details: int = 20_000


@dataclass(frozen=True)
class ClassifiedInput:
    """单行输入的分类结果：原始行、类别、规范化地址与错误信息。"""
    raw_line: str
    category: InputCategory
    canonical_url: str | None
    duplicate_of: int | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class DiscoveredPaper:
    """发现阶段得到的试卷条目及其来源信息。"""
    source_url: str
    canonical_url: str
    source_external_id: str | None
    source_title: str | None
    discovered_from_url: str | None
    source_grade: str | None = None
    source_province: str | None = None


@dataclass(frozen=True)
class DiscoveryResult:
    """一次列表发现的结果：状态、统计以及发现的试卷与输入分类。"""
    status: DiscoveryStatus
    reason: str | None
    pages_scanned: int
    restricted_count: int
    papers: tuple[DiscoveredPaper, ...]
    classified_inputs: tuple[ClassifiedInput, ...]


def classify_submitted_urls(raw_urls: str | Sequence[str]) -> tuple[ClassifiedInput, ...]:
    """Classify original lines while deduplicating by canonical URL."""

    lines = raw_urls.splitlines() if isinstance(raw_urls, str) else list(raw_urls)
    seen: dict[str, int] = {}
    results: list[ClassifiedInput] = []
    for raw_line in lines:
        classification = classify_source_url(str(raw_line))
        canonical = classification.normalized_url
        if not classification.accepted or canonical is None:
            results.append(
                ClassifiedInput(
                    raw_line=str(raw_line),
                    category="invalid",
                    canonical_url=canonical,
                    error_code=classification.error_code,
                    error_message=classification.error_message,
                )
            )
            continue
        if canonical in seen:
            results.append(
                ClassifiedInput(
                    raw_line=str(raw_line),
                    category="duplicate",
                    canonical_url=canonical,
                    duplicate_of=seen[canonical],
                )
            )
            continue
        seen[canonical] = len(results)
        results.append(
            ClassifiedInput(
                raw_line=str(raw_line),
                category=_accepted_category(classification),
                canonical_url=canonical,
            )
        )
    return tuple(results)


async def discover_zjw_urls(
    raw_urls: str | Sequence[str],
    *,
    fetch: FetchHtml,
    auto_paginate: bool = True,
    sleeper: Sleeper = asyncio.sleep,
    random_wait: Callable[[], float] | None = None,
    cancel_requested: CancelCheck = lambda: False,
    limits: DiscoveryLimits = DiscoveryLimits(),
) -> DiscoveryResult:
    """Discover canonical detail URLs by following only real next-page links."""

    classified = classify_submitted_urls(raw_urls)
    papers: list[DiscoveredPaper] = []
    seen_details: set[str] = set()
    list_inputs: list[str] = []
    for item in classified:
        if item.category == "detail" and item.canonical_url:
            _append_direct_detail(papers, seen_details, item.canonical_url)
        elif item.category == "list" and item.canonical_url:
            list_inputs.append(item.canonical_url)

    if not papers and not list_inputs:
        return DiscoveryResult(
            status=DiscoveryStatus.failed,
            reason="no_valid_urls",
            pages_scanned=0,
            restricted_count=0,
            papers=(),
            classified_inputs=classified,
        )
    if len(papers) > limits.max_details:
        return _result(
            DiscoveryStatus.paused,
            "detail_limit_reached",
            0,
            0,
            papers[: limits.max_details],
            classified,
        )

    pages_scanned = 0
    restricted_count = 0
    page_fingerprints: set[str] = set()
    visited_page_urls: set[str] = set()
    wait_for_next = random_wait or (lambda: random.uniform(5.0, 10.0))
    has_fetched_list_page = False

    for list_url in list_inputs:
        current_url: str | None = list_url
        consecutive_empty_pages = 0
        while current_url:
            if await _resolve(cancel_requested()):
                return _result(
                    DiscoveryStatus.cancelled,
                    "cancel_requested",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            if pages_scanned >= limits.max_pages:
                return _result(
                    DiscoveryStatus.paused,
                    "page_limit_reached",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            if current_url in visited_page_urls:
                return _result(
                    DiscoveryStatus.paused,
                    "page_url_cycle",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            if has_fetched_list_page:
                await _resolve(sleeper(wait_for_next()))
                if await _resolve(cancel_requested()):
                    return _result(
                        DiscoveryStatus.cancelled,
                        "cancel_requested",
                        pages_scanned,
                        restricted_count,
                        papers,
                        classified,
                    )
            visited_page_urls.add(current_url)

            try:
                fetched = await fetch(current_url)
                has_fetched_list_page = True
                parsed = parse_list_page(fetched.html, fetched.url)
            except UnsafeRedirect:
                return _result(
                    DiscoveryStatus.failed,
                    "unsafe_redirect_or_next_link",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            except httpx.TimeoutException:
                return _result(
                    DiscoveryStatus.failed,
                    "fetch_timeout",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            except httpx.HTTPStatusError as exc:
                reason = RESTRICTED_STATUS_REASONS.get(exc.response.status_code)
                if reason:
                    return _result(
                        DiscoveryStatus.paused,
                        reason,
                        pages_scanned,
                        restricted_count + 1,
                        papers,
                        classified,
                    )
                return _result(
                    DiscoveryStatus.failed,
                    "fetch_failed",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            except (CollectorFetchError, httpx.HTTPError):
                return _result(
                    DiscoveryStatus.failed,
                    "fetch_failed",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )

            pages_scanned += 1
            if parsed.restriction_reason:
                restricted_count += 1
                return _result(
                    DiscoveryStatus.paused,
                    parsed.restriction_reason,
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            if parsed.fingerprint in page_fingerprints:
                return _result(
                    DiscoveryStatus.paused,
                    "repeated_page_fingerprint",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            page_fingerprints.add(parsed.fingerprint)

            consecutive_empty_pages = consecutive_empty_pages + 1 if not parsed.details else 0
            for detail in parsed.details:
                if detail.canonical_url in seen_details:
                    continue
                if len(papers) >= limits.max_details:
                    return _result(
                        DiscoveryStatus.paused,
                        "detail_limit_reached",
                        pages_scanned,
                        restricted_count,
                        papers,
                        classified,
                    )
                seen_details.add(detail.canonical_url)
                papers.append(
                    DiscoveredPaper(
                        source_url=detail.source_url,
                        canonical_url=detail.canonical_url,
                        source_external_id=detail.source_external_id,
                        source_title=detail.source_title,
                        discovered_from_url=current_url,
                    )
                )
            if consecutive_empty_pages >= 3:
                return _result(
                    DiscoveryStatus.paused,
                    "consecutive_empty_pages",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            if not auto_paginate or parsed.next_url is None:
                break
            if pages_scanned >= limits.max_pages:
                return _result(
                    DiscoveryStatus.paused,
                    "page_limit_reached",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            if parsed.next_url in visited_page_urls:
                return _result(
                    DiscoveryStatus.paused,
                    "page_url_cycle",
                    pages_scanned,
                    restricted_count,
                    papers,
                    classified,
                )
            current_url = parsed.next_url

    return _result(
        DiscoveryStatus.completed,
        None,
        pages_scanned,
        restricted_count,
        papers,
        classified,
    )


def _accepted_category(classification: UrlClassification) -> Literal["detail", "list"]:
    return "detail" if classification.page_type == "detail" else "list"


def _append_direct_detail(
    papers: list[DiscoveredPaper],
    seen_details: set[str],
    canonical_url: str,
) -> None:
    if canonical_url in seen_details:
        return
    seen_details.add(canonical_url)
    papers.append(
        DiscoveredPaper(
            source_url=canonical_url,
            canonical_url=canonical_url,
            source_external_id=extract_source_external_id(canonical_url),
            source_title=None,
            discovered_from_url=None,
        )
    )


async def _resolve(value):
    if isinstance(value, Awaitable):
        return await value
    return value


def _result(
    status: DiscoveryStatus,
    reason: str | None,
    pages_scanned: int,
    restricted_count: int,
    papers: Sequence[DiscoveredPaper],
    classified: Sequence[ClassifiedInput],
) -> DiscoveryResult:
    return DiscoveryResult(
        status=status,
        reason=reason,
        pages_scanned=pages_scanned,
        restricted_count=restricted_count,
        papers=tuple(papers),
        classified_inputs=tuple(classified),
    )
