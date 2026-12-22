"""Bounded, pinned ZJW requests; authorization and challenge cookies stay host-only.

Only normal website permission checks are used. Signed image URLs are ephemeral.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
import fcntl
import hashlib
from http.cookies import SimpleCookie
import json
import logging
import random
from email.utils import parsedate_to_datetime
import os
from pathlib import Path
import re
import tempfile
import time
from urllib.parse import quote, urlencode, urlsplit

import fitz
import httpx

from app.config import settings
from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.zjw import source_gate
from app.services.safe_http import PinnedAsyncHTTPTransport, SystemPublicResolver, resolve_public_https_target
from app.services.zjw.collector import (
    CHALLENGE_CLEANUP_RESERVE_SECONDS,
    DEFAULT_MAX_RESPONSE_BYTES,
    DEFAULT_USER_AGENT,
    MIN_CHALLENGE_RETRY_INTERVAL_SECONDS,
    FetchedHtml,
    SafeHtmlFetcher,
)
from app.services.zjw.javascript_challenge import (
    JavaScriptChallengeResult,
    JavaScriptChallengeRunner,
    ZjwOfflineJavaScriptChallengeRunner,
    resolve_javascript_challenge,
)
from app.services.zjw.cookie_session import ZjwCookiePending
from app.services.zjw.question_cookie import ANSWER_IMAGE_HOST, PAGE_HOST, ZjwCookieJar
from app.services.zjw.question_figures import source_image_kind
from app.services.zjw.asset_diagnostics import network_cause
from app.services.zjw.restrictions import (
    RESTRICTED_STATUS_REASONS,
    is_rate_limited_answer_image,
    challenge_reason,
    page_restriction,
)
from app.services.zjw.session_cookies import PageCookies, clear_shared_challenge_cookies
from app.services.zjw.url_rules import STATIC_ASSET_HOSTS

logger = logging.getLogger(__name__)
_CookieHeader = str | Callable[[], str | None] | None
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
_FORMULA_CACHE_MAX_ENTRIES = 20_000
_FORMULA_CACHE_MAX_BYTES = 512 * 1024 * 1024
_FORMULA_MAX_PIXELS = 8_000_000
_FETCH_TIMEOUT_SECONDS = 50.0
_CHALLENGE_RETRY_INTERVAL_SECONDS = MIN_CHALLENGE_RETRY_INTERVAL_SECONDS


@dataclass(frozen=True)
class _HttpResponse:
    """内部受限响应载体；正文与 Set-Cookie 不参与 repr，防止日志意外泄露。"""

    body: bytes = field(repr=False)
    content_type: str
    status_code: int
    set_cookies: tuple[str, ...] = field(default=(), repr=False)
    retry_after: str | None = field(default=None, repr=False)


class _TransientFetchError(RuntimeError):
    """仅用于内部标记瞬时网络/5xx错误，绝不携带 URL、参数或 Cookie。"""

    def __init__(self, reason: str, *, http_status: int | None = None, retry_after=None, content_type=None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.http_status = http_status
        self.retry_after = retry_after
        self.content_type = content_type


def _retry_wait(exc, index):
    """不在上游 Retry-After 窗口内抢跑，也不占着工作进程长时间等待。"""
    delay = _RETRY_DELAYS[index]
    delay += random.uniform(0, min(0.25, delay / 4))
    hint = getattr(exc, "retry_after", None)
    if hint is None or len(hint) > 80:
        return delay
    try:
        seconds = int(hint) if hint.isascii() and hint.isdigit() else parsedate_to_datetime(hint).timestamp() - time.time()
    except (ValueError, TypeError, OverflowError, OSError):
        return delay
    if seconds > max(_RETRY_DELAYS, default=0) + 1:
        return None
    return max(seconds, delay)


def _fetch_error(exc, kind, attempt):
    error = ZjwQuestionFetchError(
        "fetch_failed", request_kind=kind, http_status=exc.http_status,
        cause_code="http_error" if exc.http_status else exc.reason,
        content_type=exc.content_type, attempt_number=attempt,
    )
    error.retry_after = exc.retry_after
    return error


def _safe_host(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
        return host if host in IMAGE_HOSTS else "unknown"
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


def _make_formula_room(root: Path, size: int) -> tuple[int, int]:
    """在发布锁内预留容量。只在首次写入、异常中断或触顶时扫描目录。"""
    usage = root / ".usage"
    try:
        count, used = map(int, usage.read_text(encoding="ascii").split())
    except (FileNotFoundError, ValueError):
        count, used = -1, -1
    if 0 <= count < _FORMULA_CACHE_MAX_ENTRIES and 0 <= used <= _FORMULA_CACHE_MAX_BYTES - size:
        return count, used

    entries = []
    for path in root.glob("??/*.bin"):
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        entries.append((stat.st_mtime_ns, path, stat.st_size))
    count, used = len(entries), sum(item[2] for item in entries)
    # 触顶时批量腾出 5%，避免接下来每次写入都遍历两万张图。
    max_count = _FORMULA_CACHE_MAX_ENTRIES - 1
    max_bytes = _FORMULA_CACHE_MAX_BYTES - size
    if count > max_count:
        max_count -= max_count // 20
    if used > max_bytes:
        max_bytes -= max_bytes // 20
    for _, path, length in sorted(entries):
        if count <= max_count and used <= max_bytes:
            break
        path.unlink(missing_ok=True)
        count -= 1
        used -= length
    return count, used


def _read_formula_cache(url: str) -> bytes | None:
    target = _formula_cache_path(url)
    if target is None:
        return None
    try:
        stat = target.stat()
    except OSError:
        return None
    if not target.is_file() or not 0 < stat.st_size <= MAX_ASSET_BYTES:
        return None
    try:
        data = target.read_bytes()
    except OSError:
        return None
    if len(data) != stat.st_size or not _decodes_within_pixel_budget(data):
        return None
    return data


def _write_formula_cache(url: str, data: bytes) -> None:
    target = _formula_cache_path(url)
    if (target is None or len(data) > _FORMULA_CACHE_MAX_BYTES or _FORMULA_CACHE_MAX_ENTRIES < 1
            or not _decodes_within_pixel_budget(data)):
        return
    tmp_path: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        root = _formula_cache_root()
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".zjw-formula-", delete=False) as handle:
            tmp_path = handle.name
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        with (root / ".publish.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if target.exists():
                if _read_formula_cache(url) is not None:
                    return
                target.unlink(missing_ok=True)
            count, used = _make_formula_room(root, len(data))
            # 先失效账本。若进程在替换和记账之间退出，下次写入自动重建。
            usage = root / ".usage"
            usage.unlink(missing_ok=True)
            os.replace(tmp_path, target)
            tmp_path = None
            pending = root / ".usage.tmp"
            pending.write_text(f"{count + 1} {used + len(data)}", encoding="ascii")
            os.replace(pending, usage)
    except OSError:
        logger.warning("ZJW formula disk cache write skipped")
    finally:
        if tmp_path is not None:
            _unlink_quietly(Path(tmp_path))


class ZjwQuestionFetchError(RuntimeError):
    """组卷网题目抓取失败异常，携带错误码。"""
    def __init__(
        self, code: str, *, request_kind: str | None = None, http_status: int | None = None,
        content_type=None, response_bytes=None, cause_code=None, attempt_number=None, restriction_reason=None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.content_type = content_type
        self.response_bytes = response_bytes
        self.cause_code = cause_code
        self.restriction_reason = restriction_reason
        self.attempt_number = attempt_number
        self.request_kind = request_kind
        self.http_status = http_status


def is_missing_static_image(exc: ZjwQuestionFetchError, url: str) -> bool:
    """只有已准入的静态题面图片返回明确 404 时才可逐题交人工。"""
    return (
        exc.code == "fetch_failed" and exc.request_kind == "image" and exc.http_status == 404
        and (target := _parse_image_url(url)) is not None and target[0] in STATIC_ASSET_HOSTS
    )


def _restricted_body_reason(body: bytes) -> str | None:
    return challenge_reason(body[:65536].decode("utf-8", errors="replace"))


def _is_check_parse_javascript_challenge(body: bytes, content_type: str) -> str | None:
    """判定 check_ques_parse 响应是否为可离线求解的 JS / 阿里云 WAF 挑战页。"""
    if not body:
        return None
    if content_type and content_type not in {"text/html", "application/xhtml+xml", "text/plain"}:
        return None
    html = body.decode("utf-8", errors="replace")
    if "<" not in html:
        return None
    return html if challenge_reason(html) == "javascript_challenge" else None


async def _await_challenge_resolution(
    runner: JavaScriptChallengeRunner,
    *,
    url: str,
    html: str,
    user_agent: str,
    timeout: float,
    cancel_requested: Callable[[], bool] | None,
) -> JavaScriptChallengeResult | None:
    """在超时与取消边界内执行离线 JS 挑战求解，中断时等待子进程彻底回收。"""
    if cancel_requested is not None and cancel_requested():
        raise ZjwQuestionFetchError("cancelled")
    task = asyncio.create_task(
        resolve_javascript_challenge(
            runner,
            url=url,
            html=html,
            user_agent=user_agent,
        )
    )
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    try:
        while not task.done():
            if cancel_requested is not None and cancel_requested():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                raise ZjwQuestionFetchError("cancelled")
            remaining = end - loop.time()
            if remaining <= 0:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                logger.warning("ZJW answer challenge_runner_timeout")
                return JavaScriptChallengeResult((), timed_out=True)
            await asyncio.wait({task}, timeout=min(0.1, remaining))
        return task.result()
    except asyncio.CancelledError:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        raise


@dataclass(frozen=True)
class _StudentCookieHeader:
    read: Callable[[], str]
    check: Callable[[], Awaitable[None]]

    def __call__(self) -> str:
        return self.read()

    def read_or_recheck(self, *, rechecked: bool) -> str | None:
        """空字符串允许公开访问。仅新版本待检时返回 None，要求释放槽后重检。"""
        try:
            return self.read()
        except RuntimeError as exc:
            # 导入阶段会包装凭据错误，并保留原始异常。
            if not rechecked and isinstance(exc.__cause__ or exc, ZjwCookiePending):
                return None
            raise


class _AuthorizedHtmlFetcher(SafeHtmlFetcher):
    def __init__(self, *, request_cookie, **kwargs):
        super().__init__(**kwargs)
        self._request_cookie = request_cookie

    async def _fetch_once(self, client, url, *, session):
        path = urlsplit(url).path or "/"
        response = await _request_with_cookies(
            url, cookie_header=self._request_cookie(session, path), kind="page", client=client,
            resolver=self._resolver,
        )
        session.accept(response.set_cookies, path)
        if response.content_type not in {"text/html", "application/xhtml+xml", "text/plain", "application/javascript", "text/javascript"}:
            raise ZjwQuestionFetchError(
                "unexpected_content", request_kind="page", http_status=response.status_code,
                content_type=response.content_type, response_bytes=len(response.body),
            )
        headers = {"retry-after": response.retry_after} if response.retry_after else {}
        return FetchedHtml(url, response.body.decode("utf-8", errors="replace"), response.status_code, headers)


class QuestionFetcher:
    """Job-local session; no cookie or URL is stored in a job or model prompt."""
    def __init__(self, *, transport=None, resolver=None, challenge_runner=None, enable_disk_cache: bool | None = None,
                 page_interval=None, check_page=None, share_challenge_cookies: bool = True):
        self.share_challenge_cookies = share_challenge_cookies
        self.page_interval = page_interval or (lambda: random.randint(10, 20))
        self.check_page = check_page
        self.transport = transport
        self.resolver = resolver or SystemPublicResolver()
        self.challenge_runner = challenge_runner
        self.student_cookie_reader: Callable[[], ZjwCookieJar | None] | None = None
        self.student_cookie_check: Callable[[], Awaitable[None]] | None = None
        self.page_cookie = None
        self.answer_base = None
        self._challenge_epoch = 0
        self._last_challenge_succeeded = False
        self._last_challenge_timeout = False
        self._challenge_lock: asyncio.Lock | None = None
        self._challenge_lock_loop: asyncio.AbstractEventLoop | None = None
        # 注入测试 transport 时默认关闭磁盘缓存，避免污染或读取宿主 STORAGE_ROOT；真实运行时开启公式缓存。
        self._disk_cache_enabled = (transport is None) if enable_disk_cache is None else bool(enable_disk_cache)
        self._image_cache: dict[str, bytes] = {}
        self._missing_static_images: set[str] = set()
        self._image_cache_bytes = 0
        self._answer_cache: dict[str, bytes] = {}
        self._answer_cache_bytes = 0

    @property
    def page_cookie(self) -> str:
        return self._page_session.header()

    @page_cookie.setter
    def page_cookie(self, header: str | None) -> None:
        self._page_session = PageCookies(header)

    def _get_challenge_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._challenge_lock is None or self._challenge_lock_loop is not loop:
            self._challenge_lock = asyncio.Lock()
            self._challenge_lock_loop = loop
        return self._challenge_lock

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
        self._page_session = PageCookies(header, previous=self._page_session)
        cookies = SimpleCookie()
        cookies.load(self.page_cookie or "")
        user_token = cookies.get("user_token")
        cookie_bank = cookies.get("bankId")
        if (
            not user_token
            or not user_token.value
            or (cookie_bank and any(cookie_bank.value != bank for bank in banks))
        ):
            raise ZjwQuestionFetchError("source_restricted", request_kind="session", restriction_reason="login_required")
        return user_token.value

    async def _ensure_answer_base(self) -> str:
        if self.answer_base is not None:
            return self.answer_base
        base_script = await self._html(f"https://{PAGE_HOST}/zujuan-api/base", None)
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
    def _try_parse_answer_key(body: bytes) -> str | None:
        try:
            result = json.loads(body)
            key = result.get("key") if isinstance(result, dict) else None
        except (ValueError, TypeError):
            key = None
        if not isinstance(key, str) or not key.strip() or len(key) > 2048:
            return None
        return key

    @classmethod
    def _answer_key(cls, body: bytes, *, status: int, retry_after: str | None = None) -> str:
        key = cls._try_parse_answer_key(body)
        if key is None:
            source_gate.pause(retry_after)
            raise ZjwQuestionFetchError(
                "source_restricted", request_kind="json", http_status=status,
                restriction_reason=_restricted_body_reason(body),
            )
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
        if url in self._missing_static_images:
            raise ZjwQuestionFetchError("fetch_failed", request_kind="image", http_status=404, cause_code="http_error")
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

    def _request_cookie(self, session: PageCookies | None, path: str, header: str | None = None) -> Callable[[], str]:
        """普通版鉴权只在发请求时合并，不进入可跨请求复用的页面会话。"""
        reader = self.student_cookie_reader

        def read() -> str:
            authorization = header
            if reader is not None:
                jar = reader()
                authorization = jar.header_for(PAGE_HOST) if jar else None
            # 并发素材等待期间可能已更新页面挑战票据，发送时才取当前会话。
            current = self._page_session if session is None else session
            return current.header(path, authorization=authorization)

        if reader is not None and self.student_cookie_check is not None:
            return _StudentCookieHeader(read, self.student_cookie_check)
        return read

    def _image_cookie(self, url: str, header: str | None) -> Callable[[], str]:
        path = urlsplit(url).path or "/"
        return self._request_cookie(None, path, header)

    def fetch_html(self, url, header):
        """抓取题目页 HTML。"""
        return run_fetch(self._html(url, header, paper=True))

    async def _html(self, url, header, *, paper=False):
        total_attempts = len(_RETRY_DELAYS) + 1
        host = _safe_host(url)
        for attempt in range(total_attempts):
            fetcher = _AuthorizedHtmlFetcher(
                request_cookie=self._request_cookie,
                timeout_seconds=_FETCH_TIMEOUT_SECONDS, transport=self.transport, resolver=self.resolver,
                challenge_runner=self.challenge_runner,
            )
            # Single-question URLs are not paper discovery URLs; use the bounded
            # existing challenge flow after explicit host/public-IP validation.
            try:
                with source_gate.page_policy(self.page_interval, check=self.check_page):
                    async with source_gate.page_timeout(_FETCH_TIMEOUT_SECONDS) as deadline:
                        if urlsplit(url).port not in (None, 443):
                            raise ZjwQuestionFetchError("unapproved_target", request_kind="page")
                        session = PageCookies(
                            header, previous=self._page_session,
                            share=paper and self.share_challenge_cookies,
                        )
                        response = await fetcher._fetch_with_client(
                            url, deadline=deadline, session=session,
                        )
                    reason = response.restriction_reason
                    if paper and reason is None:
                        reason = page_restriction(response.html, "paper")
                    if reason:
                        if paper:
                            source_gate.pause(response.headers.get("retry-after"))
                        raise ZjwQuestionFetchError(
                            "source_restricted", request_kind="page" if paper else "answer_endpoint",
                            http_status=response.status_code, restriction_reason=reason,
                        )
                    self._page_session = session
                    return response.html
            except ZjwQuestionFetchError as exc:
                if paper and self.share_challenge_cookies and exc.code == "source_restricted":
                    clear_shared_challenge_cookies()
                exc.attempt_number = attempt + 1
                if (exc.code == "fetch_failed" and exc.http_status in {None, *_RETRYABLE_HTTP_STATUS}
                        and exc.cause_code not in {"tls", "unapproved_target"} and attempt < len(_RETRY_DELAYS)
                        and (delay := _retry_wait(exc, attempt)) is not None):
                    logger.warning(
                        "ZJW fetch transient failure: kind=page host=%s reason=%s attempt=%d/%d",
                        host, exc.code, attempt + 1, total_attempts,
                    )
                    await asyncio.sleep(delay)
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
                raise ZjwQuestionFetchError(
                    "fetch_failed", request_kind="page", cause_code=network_cause(exc), attempt_number=attempt + 1,
                ) from None
            except ValueError as exc:
                reason = "hostname_did_not_resolve" if str(exc) == "hostname_did_not_resolve" else "invalid_target"
                if reason == "hostname_did_not_resolve" and attempt < len(_RETRY_DELAYS):
                    logger.warning(
                        "ZJW fetch transient failure: kind=page host=%s reason=dns_empty attempt=%d/%d",
                        host, attempt + 1, total_attempts,
                    )
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    continue
                logger.warning("ZJW fetch rejected: kind=page host=%s reason=%s", host, reason)
                rejected = reason != "hostname_did_not_resolve"
                raise ZjwQuestionFetchError(
                    "unapproved_target" if rejected else "fetch_failed", request_kind="page",
                    cause_code="unapproved_target" if rejected else "dns", attempt_number=attempt + 1,
                ) from None
        raise ZjwQuestionFetchError("fetch_failed")

    def fetch_image(self, url, header):
        # Never forward page authorization to a CDN, including signed answers.
        """抓取题目图片字节，命中任务内或公式磁盘缓存时直接返回，仅对同站地址附带 Cookie。"""
        cached = self._lookup_cached_image(url)
        if cached is not None:
            return cached

        async def download():
            return await fetch_image(
                url, transport=self.transport, resolver=self.resolver,
                cookie_header=self._image_cookie(url, header),
            )

        data = run_fetch(self._load_image(url, download))
        self._remember_image(url, data)
        return data

    async def _load_image(self, url, fetch, *, deadline=None, cancel_requested=None, receipt=None):
        """同一公式只允许一个下载者，等候方拿锁后重新验证磁盘原图。"""
        async def download():
            try:
                return await fetch()
            except ZjwQuestionFetchError as exc:
                # 仅任务内记忆确定的静态死链，预取之后按题消费时不再发起同一请求。
                if is_missing_static_image(exc, url) and len(self._missing_static_images) < _MAX_MEMORY_CACHE_ENTRIES:
                    self._missing_static_images.add(url)
                raise

        target = _formula_cache_path(url) if self._disk_cache_enabled else None
        if target is None:
            return await download()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 固定数量的锁文件，避免每个 URL 留下永久锁文件。冲突只会排队，不会共用缓存键。
            lock = (target.parent / ".fill.lock").open("a")
        except OSError:
            logger.warning("ZJW formula cache unavailable, using original image")
            return await download()
        with lock:
            while True:
                if cancel_requested is not None and cancel_requested():
                    raise ZjwQuestionFetchError("cancelled")
                remaining = _remaining_seconds(deadline)
                if remaining is not None and remaining <= 0:
                    raise _TransientFetchError("deadline_exceeded")
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    await _interruptible_sleep(0.05, deadline=deadline, cancel_requested=cancel_requested)
                    continue
                break
            cached = _read_formula_cache(url)
            if cached is not None:
                if receipt is not None:
                    receipt["cache_hit"] = True
                return cached
            data = await download()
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
            if url in self._missing_static_images or self._lookup_cached_image(url) is not None:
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
                                    cookie_header=self._image_cookie(url, header),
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
        cookie_header: _CookieHeader,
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
        report_failure: bool = False,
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
                if report_failure:
                    raise _fetch_error(exc, "image", attempt + 1) from None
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
                if report_failure:
                    cause = network_cause(exc) if isinstance(exc, TimeoutError) else "dns"
                    raise ZjwQuestionFetchError(
                        "fetch_failed", cause_code=cause, request_kind="image", attempt_number=attempt + 1,
                    ) from None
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
                if report_failure:
                    if str(exc) == "hostname_did_not_resolve":
                        raise ZjwQuestionFetchError(
                            "fetch_failed", request_kind="image", cause_code="dns", attempt_number=attempt + 1,
                        ) from None
                    raise ZjwQuestionFetchError("unapproved_target", request_kind="image") from None
                logger.warning("ZJW prefetch rejected: reason=invalid_target")
                return None
        return None

    async def _fetch_image_on_client(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        target,
        cookie_header: _CookieHeader,
        deadline: float | None = None,
        cancel_requested: Callable[[], bool] | None,
        receipt=None,
    ) -> bytes:
        async def download():
            return await self._download_image_on_client(
                client, url, target=target, cookie_header=cookie_header, deadline=deadline,
                cancel_requested=cancel_requested, receipt=receipt,
            )

        return await self._load_image(
            url, download, deadline=deadline, cancel_requested=cancel_requested, receipt=receipt,
        )

    async def _download_image_on_client(
        self, client, url, *, target, cookie_header: _CookieHeader, deadline, cancel_requested, receipt,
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
                body, content_type, status = await _stream_on_client(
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
                    raise ZjwQuestionFetchError(
                        "unexpected_content", request_kind="image", http_status=status,
                        content_type=content_type, response_bytes=len(body),
                    )
                if receipt is not None:
                    receipt.update(http_status=status, response_bytes=len(body), content_type=content_type,
                                   attempt_number=attempt + 1)
                return body
            except ZjwQuestionFetchError as exc:
                exc.attempt_number = attempt + 1
                raise
            except _TransientFetchError as exc:
                logger.warning(
                    "ZJW fetch transient failure: kind=image host=%s reason=%s attempt=%d/%d",
                    host, exc.reason, attempt + 1, total_attempts,
                )
                if attempt < len(_RETRY_DELAYS) and exc.reason != "tls" and (delay := _retry_wait(exc, attempt)) is not None:
                    await _interruptible_sleep(
                        delay,
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
                    continue
                raise _fetch_error(exc, "image", attempt + 1) from None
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

    async def _resolve_check_parse_challenge(
        self,
        *,
        url: str,
        html: str,
        set_cookies: Sequence[str],
        seen_epoch: int,
        received_at: float,
        deadline: float,
        cancel_requested: Callable[[], bool] | None,
    ) -> bool:
        """单飞合并 check_ques_parse 的 WAF 离线挑战续签，仅更新内存 page_cookie。"""
        lock = self._get_challenge_lock()
        async with lock:
            if cancel_requested is not None and cancel_requested():
                raise ZjwQuestionFetchError("cancelled")
            if self._challenge_epoch > seen_epoch:
                return self._last_challenge_succeeded

            loop = asyncio.get_running_loop()
            challenge_budget = deadline - CHALLENGE_CLEANUP_RESERVE_SECONDS - loop.time()
            self._last_challenge_timeout = challenge_budget <= 0
            if challenge_budget <= 0:
                logger.warning("ZJW answer challenge_runner_timeout")
                self._challenge_epoch += 1
                self._last_challenge_succeeded = False
                return False

            runner = (
                self.challenge_runner
                if self.challenge_runner is not None
                else ZjwOfflineJavaScriptChallengeRunner()
            )
            challenge_result = await _await_challenge_resolution(
                runner,
                url=url,
                html=html,
                user_agent=DEFAULT_USER_AGENT,
                timeout=challenge_budget,
                cancel_requested=cancel_requested,
            )
            session = PageCookies(previous=self._page_session)
            request_path = urlsplit(url).path or "/"
            session.accept(set_cookies, request_path)
            if not session.accept_script(challenge_result, request_path):
                self._last_challenge_timeout = isinstance(challenge_result, JavaScriptChallengeResult) and challenge_result.timed_out
                if self._last_challenge_timeout:
                    logger.warning("ZJW answer challenge_runner_timeout")
                else:
                    logger.warning("ZJW answer challenge_runner_empty")
                self._challenge_epoch += 1
                self._last_challenge_succeeded = False
                return False

            retry_delay = received_at + _CHALLENGE_RETRY_INTERVAL_SECONDS - loop.time()
            if retry_delay > 0:
                try:
                    await _interruptible_sleep(
                        retry_delay,
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
                except _TransientFetchError:
                    logger.warning("ZJW check_ques_parse challenge failed: host=%s reason=deadline_exceeded", PAGE_HOST)
                    self._challenge_epoch += 1
                    self._last_challenge_succeeded = False
                    return False

            self._page_session = session
            self._challenge_epoch += 1
            self._last_challenge_succeeded = True
            logger.info("ZJW check_ques_parse challenge resolved: host=%s", PAGE_HOST)
            return True

    async def _check_answer_key(
        self,
        *,
        check_url: str,
        detail_url: str,
        bank: str,
        question: str,
        page_client: httpx.AsyncClient | None = None,
        page_target=None,
        deadline: float | None = None,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> str:
        """执行 check_ques_parse 授权检查；命中 WAF JS 挑战时单飞续签并仅重试一次。"""
        def cookie_header() -> str:
            return self._page_session.header(urlsplit(check_url).path or "/")

        async def _post_once() -> _HttpResponse:
            if page_client is not None:
                try:
                    return await _stream_on_client_with_cookies(
                        page_client,
                        check_url,
                        target=page_target,
                        cookie_header=cookie_header,
                        kind="json",
                        method="POST",
                        data={"quesId": question, "bankId": bank},
                        referer=detail_url,
                        deadline=deadline,
                        cancel_requested=cancel_requested,
                    )
                except _TransientFetchError as exc:
                    # 授权 POST 不盲目重放，保留题号侧可识别的接口和原始状态。
                    raise _fetch_error(exc, "json", 1) from None
            return await _request_with_cookies(
                check_url,
                cookie_header=cookie_header,
                kind="json",
                method="POST",
                data={"quesId": question, "bankId": bank},
                referer=detail_url,
                transport=self.transport,
                resolver=self.resolver,
                deadline=deadline,
                cancel_requested=cancel_requested,
            )

        seen_epoch = self._challenge_epoch
        response = await _post_once()
        key = self._try_parse_answer_key(response.body)
        if key is not None:
            return key

        challenge_html = _is_check_parse_javascript_challenge(response.body, response.content_type)
        if challenge_html is None:
            source_gate.pause(response.retry_after)
            raise ZjwQuestionFetchError(
                "source_restricted", request_kind="json", http_status=response.status_code,
                restriction_reason=_restricted_body_reason(response.body),
                content_type=response.content_type, response_bytes=len(response.body),
            )

        received_at = asyncio.get_running_loop().time()
        effective_deadline = deadline if deadline is not None else received_at + _FETCH_TIMEOUT_SECONDS
        renewed = await self._resolve_check_parse_challenge(
            url=check_url,
            html=challenge_html,
            set_cookies=response.set_cookies,
            seen_epoch=seen_epoch,
            received_at=received_at,
            deadline=effective_deadline,
            cancel_requested=cancel_requested,
        )
        if not renewed:
            source_gate.pause(response.retry_after)
            raise ZjwQuestionFetchError(
                "source_restricted", request_kind="json", http_status=response.status_code,
                restriction_reason="challenge_runner_timeout" if self._last_challenge_timeout else "javascript_challenge",
                content_type=response.content_type, response_bytes=len(response.body),
            )

        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        retry_response = await _post_once()
        return self._answer_key(
            retry_response.body, status=retry_response.status_code, retry_after=retry_response.retry_after,
        )

    async def _fetch_answer_on_clients(
        self, detail_url, bank, question, *, user_token, answer_base, page_client, page_target,
        check_url, answer_client, answer_target, cancel_requested, receipt=None,
    ) -> bytes:
        """整卷预取与按题就绪共用同一授权检查及签名取图路径。"""
        key = await self._check_answer_key(
            check_url=check_url,
            detail_url=detail_url,
            bank=bank,
            question=question,
            page_client=page_client,
            page_target=page_target,
            cancel_requested=cancel_requested,
        )
        signed_url = self._signed_answer_url(answer_base, question, bank, key, user_token)
        image = await self._fetch_image_on_client(
            answer_client, signed_url, target=answer_target,
            cookie_header=None, cancel_requested=cancel_requested, receipt=receipt,
        )
        if is_rate_limited_answer_image(image):
            source_gate.pause()
            logger.warning("ZJW answer fetch rate limited: host=%s", PAGE_HOST)
            raise ZjwQuestionFetchError(
                "rate_limited", request_kind="image", http_status=(receipt or {}).get("http_status", 200),
                content_type=(receipt or {}).get("content_type"), response_bytes=len(image),
                attempt_number=(receipt or {}).get("attempt_number"),
            )
        return image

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
                        image = await self._fetch_answer_on_clients(
                            detail_url, bank, question, user_token=user_token, answer_base=answer_base,
                            page_client=page_client, page_target=page_target, check_url=check_url,
                            answer_client=answer_client, answer_target=answer_target, cancel_requested=cancel_requested,
                        )
                        self._remember_answer(detail_url, image)
                    except ZjwQuestionFetchError as exc:
                        if exc.code in {"source_restricted", "rate_limited", "cancelled"}:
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
        key = await self._check_answer_key(
            check_url=f"https://{PAGE_HOST}/zujuan-api/check_ques_parse",
            detail_url=detail_url,
            bank=bank,
            question=question,
        )
        answer_base = await self._ensure_answer_base()
        signed_url = self._signed_answer_url(answer_base, question, bank, key, user_token)
        image = await fetch_image(
            signed_url, cookie_header=None, transport=self.transport, resolver=self.resolver,
        )
        if is_rate_limited_answer_image(image):
            source_gate.pause()
            logger.warning("ZJW answer fetch rate limited: host=%s", PAGE_HOST)
            raise ZjwQuestionFetchError("rate_limited", request_kind="image", http_status=200, response_bytes=len(image))
        self._remember_answer(detail_url, image)
        return image


async def fetch_html(url, *, cookie_header: str | None = None, transport=None, resolver=None):
    """新建抓取器并抓取题目页 HTML。"""
    return await QuestionFetcher(transport=transport, resolver=resolver)._html(url, cookie_header, paper=True)


async def fetch_image(url, *, cookie_header: _CookieHeader = None, transport=None, resolver=None,
                      deadline=None, cancel_requested=None):
    """抓取图片字节并校验响应类型确实是图片。"""
    body, content_type, status = await _request(
        url, cookie_header=cookie_header, kind="image", transport=transport, resolver=resolver,
        deadline=deadline, cancel_requested=cancel_requested,
    )
    if not content_type.startswith("image/"):
        raise ZjwQuestionFetchError(
            "unexpected_content", request_kind="image", http_status=status,
            content_type=content_type, response_bytes=len(body),
        )
    return body


async def _request(url, *, cookie_header: _CookieHeader, kind, transport=None, resolver=None, client=None,
                   method="GET", data=None, referer=None, deadline=None, cancel_requested=None):
    response = await _request_with_cookies(
        url, cookie_header=cookie_header, kind=kind, transport=transport, resolver=resolver,
        client=client, method=method, data=data, referer=referer, deadline=deadline,
        cancel_requested=cancel_requested,
    )
    return response.body, response.content_type, response.status_code


async def _request_with_cookies(url, *, cookie_header: _CookieHeader, kind, transport=None, resolver=None, client=None,
                                method="GET", data=None, referer=None, deadline=None, cancel_requested=None) -> _HttpResponse:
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
            raise _fetch_error(exc, kind, 1) from None
    total_attempts = len(_RETRY_DELAYS) + 1 if method == "GET" else 1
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
            if attempt + 1 < total_attempts and exc.reason != "tls" and (delay := _retry_wait(exc, attempt)) is not None:
                await _interruptible_sleep(
                    delay,
                    deadline=deadline,
                    cancel_requested=cancel_requested,
                )
                continue
            raise _fetch_error(exc, kind, attempt + 1) from None
    raise ZjwQuestionFetchError("fetch_failed")


async def _stream_on_client(client, url, *, target, cookie_header: _CookieHeader, kind, method="GET", data=None, referer=None,
                            deadline=None, cancel_requested=None):
    response = await _stream_on_client_with_cookies(
        client, url, target=target, cookie_header=cookie_header, kind=kind,
        method=method, data=data, referer=referer, deadline=deadline,
        cancel_requested=cancel_requested,
    )
    return response.body, response.content_type, response.status_code


async def _stream_on_client_with_cookies(client, url, *, target, cookie_header: _CookieHeader, kind, method="GET", data=None,
                                         referer=None, deadline=None, cancel_requested=None) -> _HttpResponse:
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

    async def _consume(current_header: str | None) -> _HttpResponse:
        # 人工暂停在页面准入时生效，已开始的试卷仅在来源受限时中止素材请求。
        if source_gate.restricted():
            raise ZjwQuestionFetchError("source_restricted", request_kind=kind)
        headers = {"Accept-Encoding": "identity", "User-Agent": DEFAULT_USER_AGENT}
        if kind == "page":
            headers["Accept"] = "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"
            headers["Accept-Language"] = "zh-CN,zh;q=0.9"
        if current_header:
            headers["Cookie"] = current_header
        if referer:
            headers["Referer"] = referer
        client.cookies.clear()
        async with client.stream(method, url, headers=headers, data=data, auth=None, follow_redirects=False) as response:
            content_type = response.headers.get("content-type", "").split(";", 1)[0].lower().strip()
            if response.is_redirect:
                raise ZjwQuestionFetchError("unsafe_redirect", request_kind=kind, http_status=response.status_code, content_type=content_type)
            if response.status_code in RESTRICTED_STATUS_REASONS:
                source_gate.pause(response.headers.get("retry-after"))
                raise ZjwQuestionFetchError(
                    "source_restricted", request_kind=kind, http_status=response.status_code, content_type=content_type,
                    restriction_reason=RESTRICTED_STATUS_REASONS[response.status_code],
                )
            if response.status_code in _RETRYABLE_HTTP_STATUS:
                raise _TransientFetchError(
                    f"http_{response.status_code}", http_status=response.status_code,
                    retry_after=response.headers.get("retry-after"), content_type=content_type,
                )
            response.raise_for_status()
            if response.headers.get("content-encoding", "identity").lower() not in {"", "identity"}:
                raise ZjwQuestionFetchError("compressed_response", request_kind=kind, http_status=response.status_code, content_type=content_type)
            limit = MAX_ASSET_BYTES if kind == "image" else DEFAULT_MAX_RESPONSE_BYTES
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if cancel_requested is not None and cancel_requested():
                    raise ZjwQuestionFetchError("cancelled")
                body.extend(chunk)
                if len(body) > limit:
                    raise ZjwQuestionFetchError(
                        "response_too_large", request_kind=kind, http_status=response.status_code,
                        content_type=content_type, response_bytes=len(body),
                    )
            if kind == "image" and (content_type == "text/html" or b"<html" in body[:160].lower()):
                if reason := _restricted_body_reason(body):
                    source_gate.pause(response.headers.get("retry-after"))
                    raise ZjwQuestionFetchError(
                        "source_restricted", request_kind=kind, http_status=response.status_code,
                        content_type=content_type, response_bytes=len(body), restriction_reason=reason,
                    )
            set_cookies = tuple(response.headers.get_list("set-cookie")) if target.hostname == PAGE_HOST else ()
            return _HttpResponse(
                body=bytes(body),
                content_type=response.headers.get("content-type", "").split(";", 1)[0].lower().strip(),
                status_code=response.status_code,
                set_cookies=set_cookies,
                retry_after=response.headers.get("retry-after"),
            )

    try:
        header = cookie_header if target.hostname == PAGE_HOST else None
        student = isinstance(header, _StudentCookieHeader)
        rechecked = False
        while True:
            remaining = _remaining_seconds(deadline)
            if remaining is not None and remaining <= 0:
                raise _TransientFetchError("deadline_exceeded")
            if student:
                # 核验本身也要申请来源槽，必须在业务请求排队前完成。
                paused = source_gate.paused if kind == "page" else source_gate.restricted
                if paused():
                    raise source_gate.SourcePaused
                async with asyncio.timeout(remaining):
                    await header.check()
                if paused():
                    raise source_gate.SourcePaused
                # 补检完成至首次读取、页面排队两处都可能轮换，共用一次重检机会。
                if header.read_or_recheck(rechecked=rechecked) is None:
                    rechecked = True
                    continue
                remaining = _remaining_seconds(deadline)
            async with source_gate.request_slot(kind), asyncio.timeout(remaining):
                if student:
                    if cancel_requested is not None and cancel_requested():
                        raise ZjwQuestionFetchError("cancelled")
                    current_header = header.read_or_recheck(rechecked=rechecked)
                    if current_header is None:
                        rechecked = True
                        continue
                else:
                    current_header = header() if callable(header) else header
                return await _consume(current_header)
    except source_gate.SourcePaused:
        if kind == "page":
            raise
        raise ZjwQuestionFetchError("source_restricted", request_kind=kind) from None
    except TimeoutError:
        raise _TransientFetchError("timeout") from None
    except httpx.HTTPStatusError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=http_%s", kind, host, exc.response.status_code)
        raise ZjwQuestionFetchError(
            "fetch_failed", request_kind=kind, http_status=exc.response.status_code, cause_code="http_error",
            content_type=exc.response.headers.get("content-type", "").split(";", 1)[0].lower().strip(),
        ) from None
    except (httpx.TransportError, OSError) as exc:
        # Never include exceptions' request URLs (answer URLs contain tokens).
        raise _TransientFetchError(network_cause(exc)) from None
    except httpx.HTTPError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=%s", kind, host, type(exc).__name__)
        raise ZjwQuestionFetchError("fetch_failed") from None
    finally:
        client.cookies.clear()


async def _request_once(url, *, cookie_header: _CookieHeader, kind, transport=None, resolver=None, client=None,
                        method="GET", data=None, referer=None, deadline=None, cancel_requested=None) -> _HttpResponse:
    approved = IMAGE_HOSTS if kind == "image" else {PAGE_HOST}
    try:
        target = await _resolve_with_deadline(
            url,
            resolver=resolver or SystemPublicResolver(),
            approved_hosts=set(approved),
            deadline=deadline,
        )
    except OSError as exc:
        raise _TransientFetchError(network_cause(exc)) from None
    except ValueError as exc:
        if str(exc) == "hostname_did_not_resolve":
            raise _TransientFetchError("dns") from None
        logger.warning("ZJW fetch rejected: kind=%s reason=invalid_target", kind)
        raise ZjwQuestionFetchError("fetch_failed") from None
    if client is None:
        async with httpx.AsyncClient(transport=transport or PinnedAsyncHTTPTransport(target), timeout=50,
                                     follow_redirects=False, trust_env=False) as owned:
            return await _stream_on_client_with_cookies(
                owned, url, target=target, cookie_header=cookie_header, kind=kind,
                method=method, data=data, referer=referer,
                deadline=deadline, cancel_requested=cancel_requested,
            )
    return await _stream_on_client_with_cookies(
        client, url, target=target, cookie_header=cookie_header, kind=kind,
        method=method, data=data, referer=referer,
        deadline=deadline, cancel_requested=cancel_requested,
    )


def run_fetch(awaitable):
    """在同步上下文中执行异步抓取任务。"""
    return asyncio.run(awaitable)
