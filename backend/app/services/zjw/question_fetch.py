"""Bounded, pinned ZJW requests; authorization and challenge cookies stay host-only.

Only normal website permission checks are used. Signed image URLs are ephemeral.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import hashlib
from http.cookies import SimpleCookie
import logging
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, urlencode, urlsplit

import httpx

from app.config import settings
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.safe_http import PinnedAsyncHTTPTransport, SystemPublicResolver, resolve_public_https_target
from app.services.zjw.collector import DEFAULT_MAX_RESPONSE_BYTES, FetchedHtml, SafeHtmlFetcher
from app.services.zjw.question_cookie import ANSWER_IMAGE_HOST, PAGE_HOST
from app.services.zjw.question_figures import source_image_kind
from app.services.zjw.url_rules import STATIC_ASSET_HOSTS

logger = logging.getLogger(__name__)
IMAGE_HOSTS = frozenset({PAGE_HOST, ANSWER_IMAGE_HOST, *STATIC_ASSET_HOSTS})
_RETRY_DELAYS = (0.5, 1.5)
_RETRYABLE_HTTP_STATUS = frozenset({408, 500, 502, 503, 504})
_IMAGE_POOL_CONCURRENCY = 4
_MAX_MEMORY_CACHE_ENTRIES = 512
_MAX_MEMORY_CACHE_BYTES = 48 * 1024 * 1024
_FORMULA_CACHE_DIRNAME = "zjw_formula_cache"


class _TransientFetchError(RuntimeError):
    """仅用于内部标记瞬时网络/5xx错误，绝不携带 URL、参数或 Cookie。"""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _safe_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower() or "unknown"
    except ValueError:
        return "unknown"


def _is_memory_cacheable_image_url(url: str) -> bool:
    """仅对无 Cookie 的静态素材域名做任务内内存去重，绝不缓存签名答案图或鉴权页。"""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in STATIC_ASSET_HOSTS


def _is_disk_cacheable_formula_url(url: str) -> bool:
    """仅对组卷网无 query/fragment 的不可变公式资源 CDN 做跨任务本地磁盘缓存。"""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and not parsed.query
        and not parsed.fragment
        and source_image_kind(url) == "formula_asset"
    )


def _looks_like_image_payload(data: bytes) -> bool:
    if not data or len(data) > MAX_ASSET_BYTES:
        return False
    if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
        return True
    if data.startswith(b"RIFF") and len(data) >= 12 and data[8:12] == b"WEBP":
        return True
    return b"<svg" in data[:1024].lower()


def _formula_cache_path(url: str) -> Path | None:
    if not _is_disk_cacheable_formula_url(url):
        return None
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    root = (Path(settings.STORAGE_ROOT) / _FORMULA_CACHE_DIRNAME).resolve()
    target = (root / digest[:2] / f"{digest}.bin").resolve()
    if root not in target.parents:
        return None
    return target


def _read_formula_cache(url: str) -> bytes | None:
    target = _formula_cache_path(url)
    if target is None:
        return None
    try:
        if not target.is_file():
            return None
        data = target.read_bytes()
    except OSError:
        return None
    return data if _looks_like_image_payload(data) else None


def _write_formula_cache(url: str, data: bytes) -> None:
    if not _looks_like_image_payload(data):
        return
    target = _formula_cache_path(url)
    if target is None:
        return
    tmp_path: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".zjw-formula-", delete=False) as handle:
            tmp_path = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
        tmp_path = None
    except OSError:
        logger.debug("ZJW formula disk cache write skipped")
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


class ZjwQuestionFetchError(RuntimeError):
    """组卷网题目抓取失败异常，携带错误码。"""
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _merge_cookies(authorization: str | None, challenge: str | None) -> str:
    cookies = SimpleCookie()
    cookies.load(authorization or "")
    # The challenge must not replace an authorization credential of the same name.
    extra = SimpleCookie()
    extra.load(challenge or "")
    for name, value in extra.items():
        if name not in cookies:
            cookies[name] = value.value
    return "; ".join(f"{name}={value.value}" for name, value in cookies.items())


class _AuthorizedHtmlFetcher(SafeHtmlFetcher):
    def __init__(self, cookie_header, **kwargs):
        super().__init__(timeout_seconds=50, **kwargs)
        self.cookie_header = cookie_header

    async def _fetch_once(self, client, url, *, cookie_header=None):
        self.cookie_header = _merge_cookies(self.cookie_header, cookie_header)
        body, content_type = await _request(
            url, cookie_header=self.cookie_header, kind="page", client=client,
            resolver=self._resolver,
        )
        if content_type not in {"text/html", "application/xhtml+xml", "text/plain", "application/javascript", "text/javascript"}:
            raise ZjwQuestionFetchError("unexpected_content")
        return FetchedHtml(url, body.decode("utf-8", errors="replace"), 200, {})


class QuestionFetcher:
    """Job-local session; no cookie or URL is stored in a job or model prompt."""
    def __init__(self, *, transport=None, resolver=None, challenge_runner=None, enable_disk_cache: bool | None = None):
        self.transport = transport
        self.resolver = resolver or SystemPublicResolver()
        self.challenge_runner = challenge_runner
        self.page_cookie = None
        self.answer_base = None
        # 注入测试 transport 时默认关闭磁盘缓存，避免污染或读取宿主 STORAGE_ROOT；真实运行时开启公式缓存。
        self._disk_cache_enabled = (transport is None) if enable_disk_cache is None else bool(enable_disk_cache)
        self._image_cache: dict[str, bytes] = {}
        self._image_cache_bytes = 0

    def _remember_image(self, url: str, data: bytes) -> None:
        if not _is_memory_cacheable_image_url(url) or url in self._image_cache:
            return
        if (
            len(self._image_cache) >= _MAX_MEMORY_CACHE_ENTRIES
            or self._image_cache_bytes + len(data) > _MAX_MEMORY_CACHE_BYTES
        ):
            return
        self._image_cache[url] = data
        self._image_cache_bytes += len(data)

    def _lookup_cached_image(self, url: str) -> bytes | None:
        if _is_memory_cacheable_image_url(url):
            cached = self._image_cache.get(url)
            if cached is not None:
                return cached
        if self._disk_cache_enabled:
            disk = _read_formula_cache(url)
            if disk is not None:
                self._remember_image(url, disk)
                return disk
        return None

    def fetch_html(self, url, header):
        """抓取题目页 HTML。"""
        return run_fetch(self._html(url, header))

    async def _html(self, url, header):
        self.page_cookie = _merge_cookies(header, self.page_cookie)
        total_attempts = len(_RETRY_DELAYS) + 1
        host = _safe_host(url)
        for attempt in range(total_attempts):
            fetcher = _AuthorizedHtmlFetcher(
                self.page_cookie, transport=self.transport, resolver=self.resolver,
                challenge_runner=self.challenge_runner,
            )
            # Single-question URLs are not paper discovery URLs; use the bounded
            # existing challenge flow after explicit host/public-IP validation.
            loop = asyncio.get_running_loop()
            try:
                response = await asyncio.wait_for(fetcher._fetch_with_client(url, deadline=loop.time() + 50), timeout=50)
                self.page_cookie = fetcher.cookie_header
                return response.html
            except ZjwQuestionFetchError as exc:
                if exc.code == "fetch_failed" and attempt < len(_RETRY_DELAYS):
                    logger.warning(
                        "ZJW fetch transient failure: kind=page host=%s reason=%s attempt=%d/%d",
                        host, exc.code, attempt + 1, total_attempts,
                    )
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                raise
            except (OSError, TimeoutError, httpx.HTTPError) as exc:
                reason = type(exc).__name__
                logger.warning(
                    "ZJW fetch transient failure: kind=page host=%s reason=%s attempt=%d/%d",
                    host, reason, attempt + 1, total_attempts,
                )
                if attempt < len(_RETRY_DELAYS):
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                raise ZjwQuestionFetchError("fetch_failed") from None
            except ValueError as exc:
                reason = str(exc) or "invalid_target"
                if reason == "hostname_did_not_resolve" and attempt < len(_RETRY_DELAYS):
                    logger.warning(
                        "ZJW fetch transient failure: kind=page host=%s reason=dns_empty attempt=%d/%d",
                        host, attempt + 1, total_attempts,
                    )
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                logger.warning("ZJW fetch rejected: kind=page host=%s reason=%s", host, reason)
                raise ZjwQuestionFetchError("fetch_failed") from None
        raise ZjwQuestionFetchError("fetch_failed")

    def fetch_image(self, url, header):
        # Never forward page authorization to a CDN, including signed answers.
        """抓取题目图片字节，命中任务内或公式磁盘缓存时直接返回，仅对同站地址附带 Cookie。"""
        cached = self._lookup_cached_image(url)
        if cached is not None:
            return cached
        data = run_fetch(fetch_image(
            url,
            cookie_header=header if urlsplit(url).hostname == PAGE_HOST else None,
            transport=self.transport,
            resolver=self.resolver,
        ))
        self._remember_image(url, data)
        if self._disk_cache_enabled:
            _write_formula_cache(url, data)
        return data

    def prefetch_images(
        self,
        urls: Sequence[str],
        header: str | None = None,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        """按主机复用 IP 钉扎长连接池，去重并低并发预取整卷图片，显著减少握手与重复下载。"""
        return run_fetch(self._prefetch_images_async(urls, header, cancel_requested=cancel_requested))

    async def _prefetch_images_async(
        self,
        urls: Sequence[str],
        header: str | None = None,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> dict[str, bytes]:
        unique_urls = list(dict.fromkeys(url for url in urls if isinstance(url, str) and url))
        fetched: dict[str, bytes] = {}
        by_host: dict[str, list[str]] = {}
        for url in unique_urls:
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            cached = self._lookup_cached_image(url)
            if cached is not None:
                fetched[url] = cached
                continue
            host = _safe_host(url)
            if host not in IMAGE_HOSTS:
                continue
            by_host.setdefault(host, []).append(url)

        semaphore = asyncio.Semaphore(_IMAGE_POOL_CONCURRENCY)
        for host, host_urls in by_host.items():
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            target = await self._resolve_image_host_with_retry(host_urls[0])
            if target is None:
                continue
            cookie_for_host = header if host == PAGE_HOST else None
            transport = self.transport or PinnedAsyncHTTPTransport(
                target,
                max_connections=_IMAGE_POOL_CONCURRENCY,
                max_keepalive_connections=_IMAGE_POOL_CONCURRENCY,
            )
            async with httpx.AsyncClient(
                transport=transport,
                timeout=50,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async def _fetch_one(target_url: str) -> tuple[str, bytes | None]:
                    async with semaphore:
                        if cancel_requested is not None and cancel_requested():
                            raise ZjwQuestionFetchError("cancelled")
                        try:
                            data = await self._fetch_image_on_client(
                                client,
                                target_url,
                                target=target,
                                cookie_header=cookie_for_host,
                                cancel_requested=cancel_requested,
                            )
                            return target_url, data
                        except ZjwQuestionFetchError as exc:
                            if exc.code == "cancelled":
                                raise
                            # 单张预取失败留给逐题准备阶段按既定顺序处理，避免影响前面已就绪题目的进度落盘。
                            return target_url, None

                results = await asyncio.gather(*(_fetch_one(url) for url in host_urls))
            for url, data in results:
                if data is not None:
                    self._remember_image(url, data)
                    if self._disk_cache_enabled:
                        _write_formula_cache(url, data)
                    fetched[url] = data
        return fetched

    async def _resolve_image_host_with_retry(self, sample_url: str):
        host = _safe_host(sample_url)
        total_attempts = len(_RETRY_DELAYS) + 1
        for attempt in range(total_attempts):
            try:
                return await resolve_public_https_target(
                    sample_url,
                    resolver=self.resolver,
                    approved_hosts=set(IMAGE_HOSTS),
                )
            except (OSError, TimeoutError) as exc:
                logger.warning(
                    "ZJW prefetch DNS failure: host=%s reason=%s attempt=%d/%d",
                    host, type(exc).__name__, attempt + 1, total_attempts,
                )
                if attempt < len(_RETRY_DELAYS):
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                return None
            except ValueError as exc:
                if str(exc) == "hostname_did_not_resolve" and attempt < len(_RETRY_DELAYS):
                    logger.warning(
                        "ZJW prefetch DNS failure: host=%s reason=dns_empty attempt=%d/%d",
                        host, attempt + 1, total_attempts,
                    )
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                logger.warning("ZJW prefetch rejected: host=%s reason=%s", host, str(exc) or "invalid_target")
                return None
        return None

    async def _fetch_image_on_client(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        target,
        cookie_header: str | None,
        cancel_requested: Callable[[], bool] | None,
    ) -> bytes:
        host = _safe_host(url)
        total_attempts = len(_RETRY_DELAYS) + 1
        for attempt in range(total_attempts):
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            try:
                body, content_type = await _stream_on_client(
                    client,
                    url,
                    target=target,
                    cookie_header=cookie_header,
                    kind="image",
                    method="GET",
                    data=None,
                    referer=None,
                )
                if not content_type.startswith("image/"):
                    raise ZjwQuestionFetchError("unexpected_content")
                return body
            except _TransientFetchError as exc:
                logger.warning(
                    "ZJW fetch transient failure: kind=image host=%s reason=%s attempt=%d/%d",
                    host, exc.reason, attempt + 1, total_attempts,
                )
                if attempt < len(_RETRY_DELAYS):
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                raise ZjwQuestionFetchError("fetch_failed") from None
        raise ZjwQuestionFetchError("fetch_failed")

    def fetch_answer(self, detail_url, html, header):
        """抓取并解析题目答案页。"""
        return run_fetch(self._answer(detail_url, html, header))

    async def _answer(self, detail_url, html, header):
        match = re.fullmatch(r"/(\d+)q(\d+)\.html", urlsplit(detail_url).path)
        if not match or urlsplit(detail_url).hostname != PAGE_HOST:
            raise ZjwQuestionFetchError("unapproved_target")
        bank, question = match.groups()
        self.page_cookie = _merge_cookies(header, self.page_cookie)
        cookies = SimpleCookie()
        cookies.load(self.page_cookie or "")
        user_token = cookies.get("user_token")
        cookie_bank = cookies.get("bankId")
        if not user_token or not user_token.value or (cookie_bank and cookie_bank.value != bank):
            raise ZjwQuestionFetchError("source_restricted")
        # This is the exact normal form POST used by checkQuesParse in common.js.
        body, content_type = await _request(
            f"https://{PAGE_HOST}/zujuan-api/check_ques_parse",
            cookie_header=self.page_cookie, kind="json", method="POST",
            data={"quesId": question, "bankId": bank}, referer=detail_url,
            transport=self.transport, resolver=self.resolver,
        )
        try:
            import json
            result = json.loads(body)
            key = result.get("key") if isinstance(result, dict) else None
        except (ValueError, TypeError):
            key = None
        if not isinstance(key, str) or not key.strip() or len(key) > 2048:
            raise ZjwQuestionFetchError("source_restricted")
        if self.answer_base is None:
            base_script = await self._html(f"https://{PAGE_HOST}/zujuan-api/base", self.page_cookie)
            # Public base script supplies window.answerAndParse (quoted property
            # names are accepted too); never evaluate remote JS or follow URLs.
            found = re.search(r'''["']?answerAndParse["']?\s*[:=]\s*["']([^"']+)["']''', base_script)
            if not found:
                raise ZjwQuestionFetchError("answer_endpoint_unavailable")
            base = found.group(1).replace("\\/", "/").rstrip("/")
            target = urlsplit(base)
            if target.scheme != "https" or target.hostname != ANSWER_IMAGE_HOST or target.query or target.fragment:
                raise ZjwQuestionFetchError("unapproved_target")
            self.answer_base = base
        signed_url = (f"{self.answer_base}/{question}/{bank}/{quote(key, safe='')}?" +
                      urlencode({"enVqdWFu": user_token.value, "width": 884}))
        return await fetch_image(signed_url, cookie_header=None, transport=self.transport, resolver=self.resolver)


async def fetch_html(url, *, cookie_header=None, transport=None, resolver=None):
    """新建抓取器并抓取题目页 HTML。"""
    return await QuestionFetcher(transport=transport, resolver=resolver)._html(url, cookie_header)


async def fetch_image(url, *, cookie_header=None, transport=None, resolver=None):
    """抓取图片字节并校验响应类型确实是图片。"""
    body, content_type = await _request(url, cookie_header=cookie_header, kind="image", transport=transport, resolver=resolver)
    if not content_type.startswith("image/"):
        raise ZjwQuestionFetchError("unexpected_content")
    return body


async def _request(url, *, cookie_header, kind, transport=None, resolver=None, client=None,
                   method="GET", data=None, referer=None):
    host = _safe_host(url)
    if client is not None:
        try:
            return await _request_once(
                url, cookie_header=cookie_header, kind=kind, transport=transport,
                resolver=resolver, client=client, method=method, data=data, referer=referer,
            )
        except _TransientFetchError as exc:
            logger.warning("ZJW fetch failed: kind=%s host=%s reason=%s", kind, host, exc.reason)
            raise ZjwQuestionFetchError("fetch_failed") from None
    total_attempts = len(_RETRY_DELAYS) + 1
    for attempt in range(total_attempts):
        try:
            return await _request_once(
                url, cookie_header=cookie_header, kind=kind, transport=transport,
                resolver=resolver, client=None, method=method, data=data, referer=referer,
            )
        except _TransientFetchError as exc:
            logger.warning(
                "ZJW fetch transient failure: kind=%s host=%s reason=%s attempt=%d/%d",
                kind, host, exc.reason, attempt + 1, total_attempts,
            )
            if attempt < len(_RETRY_DELAYS):
                await asyncio.sleep(_RETRY_DELAYS[attempt])
                continue
            raise ZjwQuestionFetchError("fetch_failed") from None
    raise ZjwQuestionFetchError("fetch_failed")


async def _stream_on_client(client, url, *, target, cookie_header, kind, method="GET", data=None, referer=None):
    host = _safe_host(url)
    parsed = urlsplit(url)
    if parsed.scheme.lower() != "https" or (parsed.hostname or "").rstrip(".").lower() != target.hostname:
        raise ZjwQuestionFetchError("unapproved_target")
    try:
        headers = {"Accept-Encoding": "identity", "User-Agent": "MathAgent-ZJW-Discovery/1.0"}
        if cookie_header and target.hostname == PAGE_HOST:
            headers["Cookie"] = cookie_header
        if referer:
            headers["Referer"] = referer
        client.cookies.clear()
        async with client.stream(method, url, headers=headers, data=data, auth=None, follow_redirects=False) as response:
            if response.is_redirect:
                raise ZjwQuestionFetchError("unsafe_redirect")
            if response.status_code in {401, 403, 429}:
                raise ZjwQuestionFetchError("source_restricted")
            if response.status_code in _RETRYABLE_HTTP_STATUS:
                raise _TransientFetchError(f"http_{response.status_code}")
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
                raise ZjwQuestionFetchError("compressed_response")
            limit = MAX_ASSET_BYTES if kind == "image" else DEFAULT_MAX_RESPONSE_BYTES
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > limit:
                    raise ZjwQuestionFetchError("response_too_large")
            return bytes(body), response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
    except (ZjwQuestionFetchError, _TransientFetchError):
        raise
    except httpx.HTTPStatusError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=http_%s", kind, host, exc.response.status_code)
        raise ZjwQuestionFetchError("fetch_failed") from None
    except (httpx.TransportError, TimeoutError, OSError) as exc:
        # Never include exceptions' request URLs (answer URLs contain tokens).
        raise _TransientFetchError(type(exc).__name__) from None
    except httpx.HTTPError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=%s", kind, host, type(exc).__name__)
        raise ZjwQuestionFetchError("fetch_failed") from None
    finally:
        client.cookies.clear()


async def _request_once(url, *, cookie_header, kind, transport=None, resolver=None, client=None,
                        method="GET", data=None, referer=None):
    approved = IMAGE_HOSTS if kind == "image" else {PAGE_HOST}
    host = _safe_host(url)
    try:
        target = await resolve_public_https_target(url, resolver=resolver or SystemPublicResolver(), approved_hosts=set(approved))
    except (OSError, TimeoutError) as exc:
        raise _TransientFetchError(type(exc).__name__) from None
    except ValueError as exc:
        if str(exc) == "hostname_did_not_resolve":
            raise _TransientFetchError("dns_empty") from None
        logger.warning("ZJW fetch rejected: kind=%s host=%s reason=%s", kind, host, str(exc) or "invalid_target")
        raise ZjwQuestionFetchError("fetch_failed") from None
    if client is None:
        async with httpx.AsyncClient(transport=transport or PinnedAsyncHTTPTransport(target), timeout=50,
                                     follow_redirects=False, trust_env=False) as owned:
            return await _stream_on_client(
                owned, url, target=target, cookie_header=cookie_header, kind=kind,
                method=method, data=data, referer=referer,
            )
    return await _stream_on_client(
        client, url, target=target, cookie_header=cookie_header, kind=kind,
        method=method, data=data, referer=referer,
    )


def run_fetch(awaitable):
    """在同步上下文中执行异步抓取任务。"""
    return asyncio.run(awaitable)
