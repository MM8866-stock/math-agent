"""Bounded, pinned ZJW requests; authorization and challenge cookies stay host-only.

Only normal website permission checks are used. Signed image URLs are ephemeral.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from contextlib import AsyncExitStack
import hashlib
from http.cookies import SimpleCookie
import logging
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import quote, urlencode, urlsplit

import fitz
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
_PREFETCH_WINDOW = 8
_MAX_MEMORY_CACHE_ENTRIES = 512
_MAX_MEMORY_CACHE_BYTES = 48 * 1024 * 1024
_MAX_ANSWER_CACHE_ENTRIES = 128
_MAX_ANSWER_CACHE_BYTES = 48 * 1024 * 1024
_DEFAULT_ANSWER_PREFETCH_CONCURRENCY = 6
_MAX_ANSWER_PREFETCH_CONCURRENCY = 12
_FORMULA_CACHE_DIRNAME = "zjw_formula_cache"
_FORMULA_CACHE_MAX_ENTRIES = 2000
_FORMULA_MAX_PIXELS = 8_000_000
_FETCH_TIMEOUT_SECONDS = 50.0


class _TransientFetchError(RuntimeError):
    """仅用于内部标记瞬时网络/5xx错误，绝不携带 URL、参数或 Cookie。"""

    def __init__(self, reason: str, *, http_status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status


def _safe_host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower() or "unknown"
    except ValueError:
        return "unknown"


def _remaining_seconds(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    return deadline - asyncio.get_running_loop().time()


async def _interruptible_sleep(
    delay: float,
    *,
    deadline: float | None,
    cancel_requested: Callable[[], bool] | None,
) -> None:
    """按 0.1s 短步等待，期间同时响应取消与剩余截止时间。"""
    if delay <= 0:
        return
    loop = asyncio.get_running_loop()
    end = loop.time() + delay
    while True:
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        now = loop.time()
        if deadline is not None and now >= deadline:
            raise _TransientFetchError("deadline_exceeded")
        if now >= end:
            return
        step = min(0.1, end - now)
        if deadline is not None:
            step = min(step, deadline - now)
        await asyncio.sleep(max(0.0, step))


async def _resolve_with_deadline(
    url: str,
    *,
    resolver,
    approved_hosts: set[str],
    deadline: float | None,
):
    remaining = _remaining_seconds(deadline)
    if remaining is not None and remaining <= 0:
        raise _TransientFetchError("deadline_exceeded")
    if remaining is None:
        return await resolve_public_https_target(url, resolver=resolver, approved_hosts=approved_hosts)
    try:
        return await asyncio.wait_for(
            resolve_public_https_target(url, resolver=resolver, approved_hosts=approved_hosts),
            timeout=remaining,
        )
    except TimeoutError:
        raise _TransientFetchError("timeout") from None


def _parse_image_url(url: str) -> tuple[str, int] | None:
    """逐条校验图片 URL；单条非法只应被跳过，不能污染同组其他合法地址。"""
    if not isinstance(url, str) or not url:
        return None
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError:
        return None
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or hostname not in IMAGE_HOSTS
        or parsed.username
        or parsed.password
    ):
        return None
    port = 443 if port is None else port
    if not 1 <= port <= 65535:
        return None
    return hostname, port


def _is_memory_cacheable_image_url(url: str) -> bool:
    """仅对无 Cookie 的静态素材域名做任务内内存去重，绝不缓存签名答案图或鉴权页。"""
    parsed = _parse_image_url(url)
    return parsed is not None and parsed[0] in STATIC_ASSET_HOSTS


def _is_disk_cacheable_formula_url(url: str) -> bool:
    """仅对组卷网无 query/fragment 的不可变公式资源 CDN 做跨任务本地磁盘缓存。"""
    if _parse_image_url(url) is None:
        return False
    try:
        parsed = urlsplit(url)
    except ValueError:
        return False
    return (
        not parsed.query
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


def _decodes_within_pixel_budget(data: bytes) -> bool:
    """完整解码并限制像素预算，截断/损坏图片绝不进入磁盘缓存。"""
    if not _looks_like_image_payload(data):
        return False
    try:
        if b"<svg" in data[:1024].lower():
            with fitz.open(stream=data, filetype="svg") as document:
                page = document[0]
                width, height = page.rect.width, page.rect.height
                if width <= 0 or height <= 0 or width * height > _FORMULA_MAX_PIXELS:
                    return False
                pixmap = page.get_pixmap(alpha=True)
        else:
            pixmap = fitz.Pixmap(data)
        if pixmap.width <= 0 or pixmap.height <= 0:
            return False
        if pixmap.width * pixmap.height > _FORMULA_MAX_PIXELS:
            return False
        _ = pixmap.samples
        return True
    except Exception:
        return False


def _formula_cache_root() -> Path:
    return (Path(settings.STORAGE_ROOT) / _FORMULA_CACHE_DIRNAME).resolve()


def _formula_cache_path(url: str) -> Path | None:
    if not _is_disk_cacheable_formula_url(url):
        return None
    digest = hashlib.sha256(url.encode("utf-8")).hexdigest()
    root = _formula_cache_root()
    target = (root / digest[:2] / f"{digest}.bin").resolve()
    if root not in target.parents:
        return None
    return target


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _prune_formula_cache(root: Path) -> None:
    """按 mtime 淘汰最旧条目，避免磁盘缓存无界增长。"""
    try:
        entries = []
        for path in root.rglob("*.bin"):
            try:
                entries.append((path.stat().st_mtime, path))
            except OSError:
                continue
    except OSError:
        return
    excess = len(entries) - _FORMULA_CACHE_MAX_ENTRIES
    if excess <= 0:
        return
    entries.sort(key=lambda item: item[0])
    for _, path in entries[:excess]:
        _unlink_quietly(path)


def _read_formula_cache(url: str) -> bytes | None:
    target = _formula_cache_path(url)
    if target is None:
        return None
    try:
        stat = target.stat()
    except OSError:
        return None
    if not target.is_file() or not 0 < stat.st_size <= MAX_ASSET_BYTES:
        _unlink_quietly(target)
        return None
    try:
        data = target.read_bytes()
    except OSError:
        return None
    if len(data) != stat.st_size or not _decodes_within_pixel_budget(data):
        _unlink_quietly(target)
        return None
    return data


def _write_formula_cache(url: str, data: bytes) -> None:
    target = _formula_cache_path(url)
    if target is None:
        return
    if not _decodes_within_pixel_budget(data):
        return
    try:
        if target.is_file():
            existing = target.read_bytes()
            if existing == data or _decodes_within_pixel_budget(existing):
                return
    except OSError:
        pass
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
        _prune_formula_cache(_formula_cache_root())
    except OSError:
        logger.debug("ZJW formula disk cache write skipped")
    finally:
        if tmp_path is not None:
            _unlink_quietly(Path(tmp_path))


class ZjwQuestionFetchError(RuntimeError):
    """组卷网题目抓取失败异常，携带错误码。"""
    def __init__(
        self, code: str, *, request_kind: str | None = None, http_status: int | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.request_kind = request_kind
        self.http_status = http_status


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
        body, content_type, _ = await _request(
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
        self._answer_cache: dict[str, bytes] = {}
        self._answer_cache_bytes = 0

    def _remember_answer(self, detail_url: str, data: bytes) -> None:
        if detail_url in self._answer_cache:
            return
        if (
            len(self._answer_cache) >= _MAX_ANSWER_CACHE_ENTRIES
            or self._answer_cache_bytes + len(data) > _MAX_ANSWER_CACHE_BYTES
        ):
            return
        self._answer_cache[detail_url] = data
        self._answer_cache_bytes += len(data)

    @staticmethod
    def _answer_prefetch_concurrency() -> int:
        raw = os.getenv("ZJW_ANSWER_PREFETCH_CONCURRENCY", "")
        try:
            value = int(raw.strip()) if raw.strip() else _DEFAULT_ANSWER_PREFETCH_CONCURRENCY
        except ValueError:
            value = _DEFAULT_ANSWER_PREFETCH_CONCURRENCY
        return max(1, min(value, _MAX_ANSWER_PREFETCH_CONCURRENCY))

    @staticmethod
    def _parse_answer_detail_url(detail_url: str) -> tuple[str, str]:
        if not isinstance(detail_url, str) or not detail_url:
            raise ZjwQuestionFetchError("unapproved_target")
        try:
            parsed = urlsplit(detail_url)
            port = parsed.port
        except ValueError:
            raise ZjwQuestionFetchError("unapproved_target") from None
        match = re.fullmatch(r"/(\d+)q(\d+)\.html", parsed.path)
        if (
            not match
            or parsed.scheme.lower() != "https"
            or (parsed.hostname or "").rstrip(".").lower() != PAGE_HOST
            or parsed.username
            or parsed.password
            or (port is not None and port != 443)
            or parsed.query
            or parsed.fragment
        ):
            raise ZjwQuestionFetchError("unapproved_target")
        bank, question = match.groups()
        return bank, question

    def _answer_credentials(self, header: str | None, banks: set[str]) -> str:
        self.page_cookie = _merge_cookies(header, self.page_cookie)
        cookies = SimpleCookie()
        cookies.load(self.page_cookie or "")
        user_token = cookies.get("user_token")
        cookie_bank = cookies.get("bankId")
        if (
            not user_token
            or not user_token.value
            or (cookie_bank and any(cookie_bank.value != bank for bank in banks))
        ):
            raise ZjwQuestionFetchError("source_restricted", request_kind="session")
        return user_token.value

    async def _ensure_answer_base(self) -> str:
        if self.answer_base is not None:
            return self.answer_base
        base_script = await self._html(f"https://{PAGE_HOST}/zujuan-api/base", self.page_cookie)
        found = re.search(r'''["']?answerAndParse["']?\s*[:=]\s*["']([^"']+)["']''', base_script)
        if not found:
            raise ZjwQuestionFetchError("answer_endpoint_unavailable")
        base = found.group(1).replace("\\/", "/").rstrip("/")
        target = urlsplit(base)
        if (
            target.scheme != "https"
            or target.hostname != ANSWER_IMAGE_HOST
            or target.port not in {None, 443}
            or target.username
            or target.password
            or target.query
            or target.fragment
        ):
            raise ZjwQuestionFetchError("unapproved_target")
        self.answer_base = base
        return base

    @staticmethod
    def _answer_key(body: bytes, *, status: int) -> str:
        try:
            import json

            result = json.loads(body)
            key = result.get("key") if isinstance(result, dict) else None
        except (ValueError, TypeError):
            key = None
        if not isinstance(key, str) or not key.strip() or len(key) > 2048:
            raise ZjwQuestionFetchError("source_restricted", request_kind="json", http_status=status)
        return key

    @staticmethod
    def _signed_answer_url(base: str, question: str, bank: str, key: str, user_token: str) -> str:
        return (
            f"{base}/{question}/{bank}/{quote(key, safe='')}?"
            + urlencode({"enVqdWFu": user_token, "width": 884})
        )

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

    def _memory_budget_exhausted(self) -> bool:
        return (
            len(self._image_cache) >= _MAX_MEMORY_CACHE_ENTRIES
            or self._image_cache_bytes >= _MAX_MEMORY_CACHE_BYTES
        )

    def prefetch_images(
        self,
        urls: Sequence[str],
        header: str | None = None,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> None:
        """按 (hostname, port) 复用 IP 钉扎长连接池，按有界窗口预取；结果仅进入受限内存缓存。"""
        run_fetch(self._prefetch_images_async(urls, header, cancel_requested=cancel_requested))

    async def _prefetch_images_async(
        self,
        urls: Sequence[str],
        header: str | None = None,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + _FETCH_TIMEOUT_SECONDS
        unique_urls = list(dict.fromkeys(url for url in urls if isinstance(url, str) and url))
        by_target: dict[tuple[str, int], list[str]] = {}
        for url in unique_urls:
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            parsed = _parse_image_url(url)
            if parsed is None:
                continue
            if self._lookup_cached_image(url) is not None:
                continue
            by_target.setdefault(parsed, []).append(url)

        semaphore = asyncio.Semaphore(_IMAGE_POOL_CONCURRENCY)
        try:
            for (host, _port), target_urls in by_target.items():
                if self._memory_budget_exhausted():
                    return
                if cancel_requested is not None and cancel_requested():
                    raise ZjwQuestionFetchError("cancelled")
                remaining = _remaining_seconds(deadline)
                if remaining is not None and remaining <= 0:
                    return
                target = await self._resolve_image_host_with_retry(
                    target_urls[0],
                    deadline=deadline,
                    cancel_requested=cancel_requested,
                )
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
                    for start in range(0, len(target_urls), _PREFETCH_WINDOW):
                        if self._memory_budget_exhausted():
                            return
                        window = target_urls[start:start + _PREFETCH_WINDOW]
                        tasks = [
                            asyncio.create_task(
                                self._prefetch_one(
                                    client,
                                    url,
                                    target=target,
                                    cookie_header=cookie_for_host,
                                    deadline=deadline,
                                    cancel_requested=cancel_requested,
                                    semaphore=semaphore,
                                )
                            )
                            for url in window
                        ]
                        try:
                            results = await asyncio.gather(*tasks)
                        except BaseException:
                            for task in tasks:
                                task.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                            raise
                        for url, data in results:
                            if data is not None:
                                self._remember_image(url, data)
                                if self._disk_cache_enabled:
                                    _write_formula_cache(url, data)
                        if self._memory_budget_exhausted():
                            return
        except _TransientFetchError:
            logger.warning("ZJW prefetch stopped: reason=deadline")
            return

    async def _prefetch_one(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        target,
        cookie_header: str | None,
        deadline: float,
        cancel_requested: Callable[[], bool] | None,
        semaphore: asyncio.Semaphore,
    ) -> tuple[str, bytes | None]:
        async with semaphore:
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            try:
                data = await self._fetch_image_on_client(
                    client,
                    url,
                    target=target,
                    cookie_header=cookie_header,
                    deadline=deadline,
                    cancel_requested=cancel_requested,
                )
                return url, data
            except ZjwQuestionFetchError as exc:
                if exc.code in {"cancelled", "source_restricted"}:
                    raise
                # 单张预取失败留给逐题准备阶段按既定顺序处理，避免影响前面已就绪题目的进度落盘。
                return url, None

    async def _resolve_image_host_with_retry(
        self,
        sample_url: str,
        *,
        deadline: float | None = None,
        cancel_requested: Callable[[], bool] | None = None,
    ):
        host = _safe_host(sample_url)
        total_attempts = len(_RETRY_DELAYS) + 1
        for attempt in range(total_attempts):
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            try:
                return await _resolve_with_deadline(
                    sample_url,
                    resolver=self.resolver,
                    approved_hosts=set(IMAGE_HOSTS),
                    deadline=deadline,
                )
            except _TransientFetchError as exc:
                logger.warning(
                    "ZJW prefetch DNS failure: host=%s reason=%s attempt=%d/%d",
                    host, exc.reason, attempt + 1, total_attempts,
                )
                if attempt < len(_RETRY_DELAYS):
                    await _interruptible_sleep(
                        _RETRY_DELAYS[attempt],
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
                    continue
                return None
            except (OSError, TimeoutError) as exc:
                logger.warning(
                    "ZJW prefetch DNS failure: host=%s reason=%s attempt=%d/%d",
                    host, type(exc).__name__, attempt + 1, total_attempts,
                )
                if attempt < len(_RETRY_DELAYS):
                    await _interruptible_sleep(
                        _RETRY_DELAYS[attempt],
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
                    continue
                return None
            except ValueError as exc:
                if str(exc) == "hostname_did_not_resolve" and attempt < len(_RETRY_DELAYS):
                    logger.warning(
                        "ZJW prefetch DNS failure: host=%s reason=dns_empty attempt=%d/%d",
                        host, attempt + 1, total_attempts,
                    )
                    await _interruptible_sleep(
                        _RETRY_DELAYS[attempt],
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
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
        deadline: float | None = None,
        cancel_requested: Callable[[], bool] | None,
    ) -> bytes:
        host = _safe_host(url)
        total_attempts = len(_RETRY_DELAYS) + 1
        for attempt in range(total_attempts):
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            remaining = _remaining_seconds(deadline)
            if remaining is not None and remaining <= 0:
                raise _TransientFetchError("deadline_exceeded")
            try:
                body, content_type, _ = await _stream_on_client(
                    client,
                    url,
                    target=target,
                    cookie_header=cookie_header,
                    kind="image",
                    method="GET",
                    data=None,
                    referer=None,
                    deadline=deadline,
                    cancel_requested=cancel_requested,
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
                    await _interruptible_sleep(
                        _RETRY_DELAYS[attempt],
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
                    continue
                raise ZjwQuestionFetchError("fetch_failed") from None
        raise ZjwQuestionFetchError("fetch_failed")

    def prefetch_answers(
        self,
        detail_urls: Sequence[str],
        header: str | None = None,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> None:
        """并发预取解析版答案图；缓存仅属于当前抓取器并受内存预算限制。"""
        run_fetch(self._prefetch_answers_async(detail_urls, header, cancel_requested=cancel_requested))

    async def _prefetch_answers_async(
        self,
        detail_urls: Sequence[str],
        header: str | None = None,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> None:
        parsed_items: list[tuple[str, str, str]] = []
        for detail_url in dict.fromkeys(url for url in detail_urls if isinstance(url, str) and url):
            if detail_url in self._answer_cache:
                continue
            try:
                bank, question = self._parse_answer_detail_url(detail_url)
            except ZjwQuestionFetchError:
                continue
            parsed_items.append((detail_url, bank, question))
        if not parsed_items:
            return
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        user_token = self._answer_credentials(header, {bank for _, bank, _ in parsed_items})
        answer_base = await self._ensure_answer_base()
        await self._prefetch_answers_with_clients(
            parsed_items, user_token=user_token, answer_base=answer_base,
            cancel_requested=cancel_requested,
        )

    async def _prefetch_answers_with_clients(
        self,
        parsed_items: Sequence[tuple[str, str, str]],
        *,
        user_token: str,
        answer_base: str,
        cancel_requested: Callable[[], bool] | None,
    ) -> None:
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        check_url = f"https://{PAGE_HOST}/zujuan-api/check_ques_parse"
        try:
            page_target = await resolve_public_https_target(
                check_url, resolver=self.resolver, approved_hosts={PAGE_HOST},
            )
            answer_target = await resolve_public_https_target(
                answer_base, resolver=self.resolver, approved_hosts={ANSWER_IMAGE_HOST},
            )
        except (OSError, TimeoutError, ValueError) as exc:
            logger.warning(
                "ZJW answer prefetch DNS skipped: host=%s reason=%s", PAGE_HOST, type(exc).__name__,
            )
            return
        await self._run_answer_prefetch_tasks(
            parsed_items, user_token=user_token, answer_base=answer_base,
            check_url=check_url, page_target=page_target, answer_target=answer_target,
            cancel_requested=cancel_requested,
        )

    async def _run_answer_prefetch_tasks(
        self,
        parsed_items: Sequence[tuple[str, str, str]],
        *,
        user_token: str,
        answer_base: str,
        check_url: str,
        page_target,
        answer_target,
        cancel_requested: Callable[[], bool] | None,
    ) -> None:
        concurrency = self._answer_prefetch_concurrency()
        semaphore = asyncio.Semaphore(concurrency)
        fatal = asyncio.Event()
        async with AsyncExitStack() as stack:
            page_transport = self.transport or PinnedAsyncHTTPTransport(
                page_target, max_connections=concurrency, max_keepalive_connections=concurrency,
            )
            answer_transport = self.transport or PinnedAsyncHTTPTransport(
                answer_target, max_connections=concurrency, max_keepalive_connections=concurrency,
            )
            page_client = await stack.enter_async_context(httpx.AsyncClient(
                transport=page_transport, timeout=50, follow_redirects=False, trust_env=False,
            ))
            answer_client = await stack.enter_async_context(httpx.AsyncClient(
                transport=answer_transport, timeout=50, follow_redirects=False, trust_env=False,
            ))

            async def prefetch_one(detail_url: str, bank: str, question: str) -> None:
                async with semaphore:
                    if fatal.is_set():
                        return
                    if cancel_requested is not None and cancel_requested():
                        fatal.set()
                        raise ZjwQuestionFetchError("cancelled")
                    try:
                        body, _, status = await _stream_on_client(
                            page_client, check_url, target=page_target,
                            cookie_header=self.page_cookie, kind="json", method="POST",
                            data={"quesId": question, "bankId": bank}, referer=detail_url,
                            cancel_requested=cancel_requested,
                        )
                        key = self._answer_key(body, status=status)
                        signed_url = self._signed_answer_url(answer_base, question, bank, key, user_token)
                        image = await self._fetch_image_on_client(
                            answer_client, signed_url, target=answer_target,
                            cookie_header=None, cancel_requested=cancel_requested,
                        )
                        self._remember_answer(detail_url, image)
                    except ZjwQuestionFetchError as exc:
                        if exc.code in {"source_restricted", "cancelled"}:
                            fatal.set()
                            raise
                        logger.warning("ZJW answer prefetch skipped: host=%s reason=%s", PAGE_HOST, exc.code)
                    except (_TransientFetchError, OSError, TimeoutError, httpx.HTTPError) as exc:
                        logger.warning(
                            "ZJW answer prefetch skipped: host=%s reason=%s", PAGE_HOST, type(exc).__name__,
                        )

            tasks = [asyncio.create_task(prefetch_one(*item)) for item in parsed_items]
            watcher = None
            if cancel_requested is not None:
                async def watch_cancellation() -> None:
                    while True:
                        if cancel_requested():
                            fatal.set()
                            raise ZjwQuestionFetchError("cancelled")
                        await asyncio.sleep(0.1)

                watcher = asyncio.create_task(watch_cancellation())
            group = asyncio.gather(*tasks)
            try:
                if watcher is not None:
                    done, _ = await asyncio.wait({group, watcher}, return_when=asyncio.FIRST_COMPLETED)
                    if watcher in done:
                        await watcher
                await group
            except BaseException:
                group.cancel()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                raise
            finally:
                if watcher is not None:
                    watcher.cancel()
                    await asyncio.gather(watcher, return_exceptions=True)

    def fetch_answer(self, detail_url, html, header):
        """抓取并解析题目答案页。"""
        del html
        bank, _ = self._parse_answer_detail_url(detail_url)
        cached = self._answer_cache.get(detail_url)
        if cached is not None:
            return cached
        return run_fetch(self._answer(detail_url, header, bank=bank))

    async def _answer(self, detail_url: str, header: str | None, *, bank: str | None = None) -> bytes:
        parsed_bank, question = self._parse_answer_detail_url(detail_url)
        bank = bank or parsed_bank
        user_token = self._answer_credentials(header, {bank})
        # This is the exact normal form POST used by checkQuesParse in common.js.
        body, _, status = await _request(
            f"https://{PAGE_HOST}/zujuan-api/check_ques_parse",
            cookie_header=self.page_cookie, kind="json", method="POST",
            data={"quesId": question, "bankId": bank}, referer=detail_url,
            transport=self.transport, resolver=self.resolver,
        )
        key = self._answer_key(body, status=status)
        answer_base = await self._ensure_answer_base()
        signed_url = self._signed_answer_url(answer_base, question, bank, key, user_token)
        image = await fetch_image(
            signed_url, cookie_header=None, transport=self.transport, resolver=self.resolver,
        )
        self._remember_answer(detail_url, image)
        return image


async def fetch_html(url, *, cookie_header=None, transport=None, resolver=None):
    """新建抓取器并抓取题目页 HTML。"""
    return await QuestionFetcher(transport=transport, resolver=resolver)._html(url, cookie_header)


async def fetch_image(url, *, cookie_header=None, transport=None, resolver=None,
                      deadline=None, cancel_requested=None):
    """抓取图片字节并校验响应类型确实是图片。"""
    body, content_type, status = await _request(
        url, cookie_header=cookie_header, kind="image", transport=transport, resolver=resolver,
        deadline=deadline, cancel_requested=cancel_requested,
    )
    if not content_type.startswith("image/"):
        raise ZjwQuestionFetchError("unexpected_content", request_kind="image", http_status=status)
    return body


async def _request(url, *, cookie_header, kind, transport=None, resolver=None, client=None,
                   method="GET", data=None, referer=None, deadline=None, cancel_requested=None):
    host = _safe_host(url)
    if client is not None:
        try:
            return await _request_once(
                url, cookie_header=cookie_header, kind=kind, transport=transport,
                resolver=resolver, client=client, method=method, data=data, referer=referer,
                deadline=deadline, cancel_requested=cancel_requested,
            )
        except _TransientFetchError as exc:
            logger.warning("ZJW fetch failed: kind=%s host=%s reason=%s", kind, host, exc.reason)
            raise ZjwQuestionFetchError("fetch_failed", request_kind=kind, http_status=exc.http_status) from None
    total_attempts = len(_RETRY_DELAYS) + 1
    for attempt in range(total_attempts):
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        try:
            return await _request_once(
                url, cookie_header=cookie_header, kind=kind, transport=transport,
                resolver=resolver, client=None, method=method, data=data, referer=referer,
                deadline=deadline, cancel_requested=cancel_requested,
            )
        except _TransientFetchError as exc:
            logger.warning(
                "ZJW fetch transient failure: kind=%s host=%s reason=%s attempt=%d/%d",
                kind, host, exc.reason, attempt + 1, total_attempts,
            )
            if attempt < len(_RETRY_DELAYS):
                await _interruptible_sleep(
                    _RETRY_DELAYS[attempt],
                    deadline=deadline,
                    cancel_requested=cancel_requested,
                )
                continue
            raise ZjwQuestionFetchError("fetch_failed", request_kind=kind, http_status=exc.http_status) from None
    raise ZjwQuestionFetchError("fetch_failed")


async def _stream_on_client(client, url, *, target, cookie_header, kind, method="GET", data=None, referer=None,
                            deadline=None, cancel_requested=None):
    host = _safe_host(url)
    parsed = urlsplit(url)
    try:
        parsed_port = parsed.port
    except ValueError:
        raise ZjwQuestionFetchError("unapproved_target") from None
    effective_port = 443 if parsed_port is None else parsed_port
    if (
        parsed.scheme.lower() != "https"
        or (parsed.hostname or "").rstrip(".").lower() != target.hostname
        or parsed.username
        or parsed.password
        or effective_port != target.port
    ):
        raise ZjwQuestionFetchError("unapproved_target")

    async def _consume() -> tuple[bytes, str, int]:
        headers = {"Accept-Encoding": "identity", "User-Agent": "MathAgent-ZJW-Discovery/1.0"}
        if cookie_header and target.hostname == PAGE_HOST:
            headers["Cookie"] = cookie_header
        if referer:
            headers["Referer"] = referer
        client.cookies.clear()
        async with client.stream(method, url, headers=headers, data=data, auth=None, follow_redirects=False) as response:
            if response.is_redirect:
                raise ZjwQuestionFetchError("unsafe_redirect", request_kind=kind, http_status=response.status_code)
            if response.status_code in {401, 403, 429}:
                raise ZjwQuestionFetchError("source_restricted", request_kind=kind, http_status=response.status_code)
            if response.status_code in _RETRYABLE_HTTP_STATUS:
                raise _TransientFetchError(f"http_{response.status_code}", http_status=response.status_code)
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
                raise ZjwQuestionFetchError("compressed_response", request_kind=kind, http_status=response.status_code)
            limit = MAX_ASSET_BYTES if kind == "image" else DEFAULT_MAX_RESPONSE_BYTES
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if cancel_requested is not None and cancel_requested():
                    raise ZjwQuestionFetchError("cancelled")
                body.extend(chunk)
                if len(body) > limit:
                    raise ZjwQuestionFetchError("response_too_large", request_kind=kind, http_status=response.status_code)
            return bytes(body), response.headers.get("content-type", "").split(";", 1)[0].lower().strip(), response.status_code

    try:
        remaining = _remaining_seconds(deadline)
        if remaining is not None and remaining <= 0:
            raise _TransientFetchError("deadline_exceeded")
        if remaining is None:
            return await _consume()
        async with asyncio.timeout(remaining):
            return await _consume()
    except TimeoutError:
        raise _TransientFetchError("timeout") from None
    except httpx.HTTPStatusError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=http_%s", kind, host, exc.response.status_code)
        raise ZjwQuestionFetchError("fetch_failed", request_kind=kind, http_status=exc.response.status_code) from None
    except (httpx.TransportError, OSError) as exc:
        # Never include exceptions' request URLs (answer URLs contain tokens).
        raise _TransientFetchError(type(exc).__name__) from None
    except httpx.HTTPError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=%s", kind, host, type(exc).__name__)
        raise ZjwQuestionFetchError("fetch_failed") from None
    finally:
        client.cookies.clear()


async def _request_once(url, *, cookie_header, kind, transport=None, resolver=None, client=None,
                        method="GET", data=None, referer=None, deadline=None, cancel_requested=None):
    approved = IMAGE_HOSTS if kind == "image" else {PAGE_HOST}
    host = _safe_host(url)
    try:
        target = await _resolve_with_deadline(
            url,
            resolver=resolver or SystemPublicResolver(),
            approved_hosts=set(approved),
            deadline=deadline,
        )
    except OSError as exc:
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
                deadline=deadline, cancel_requested=cancel_requested,
            )
    return await _stream_on_client(
        client, url, target=target, cookie_header=cookie_header, kind=kind,
        method=method, data=data, referer=referer,
        deadline=deadline, cancel_requested=cancel_requested,
    )


def run_fetch(awaitable):
    """在同步上下文中执行异步抓取任务。"""
    return asyncio.run(awaitable)
