"""Bounded, pinned ZJW requests; authorization and challenge cookies stay host-only.

Only normal website permission checks are used. Signed image URLs are ephemeral.
"""
from __future__ import annotations

import asyncio
from http.cookies import SimpleCookie
import logging
import re
from urllib.parse import quote, urlencode, urlsplit

import httpx

from app.services.imports.limits import MAX_ASSET_BYTES
from app.services.safe_http import PinnedAsyncHTTPTransport, SystemPublicResolver, resolve_public_https_target
from app.services.zjw.collector import DEFAULT_MAX_RESPONSE_BYTES, FetchedHtml, SafeHtmlFetcher
from app.services.zjw.question_cookie import ANSWER_IMAGE_HOST, PAGE_HOST
from app.services.zjw.url_rules import STATIC_ASSET_HOSTS

logger = logging.getLogger(__name__)
IMAGE_HOSTS = frozenset({PAGE_HOST, ANSWER_IMAGE_HOST, *STATIC_ASSET_HOSTS})
_RETRY_DELAYS = (0.5, 1.5)
_RETRYABLE_HTTP_STATUS = frozenset({408, 500, 502, 503, 504})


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
    def __init__(self, *, transport=None, resolver=None, challenge_runner=None):
        self.transport = transport
        self.resolver = resolver or SystemPublicResolver()
        self.challenge_runner = challenge_runner
        self.page_cookie = None
        self.answer_base = None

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
        """抓取题目图片字节，仅对同站地址附带 Cookie。"""
        return run_fetch(fetch_image(url, cookie_header=header if urlsplit(url).hostname == PAGE_HOST else None,
                                     transport=self.transport, resolver=self.resolver))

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


async def _request_once(url, *, cookie_header, kind, transport=None, resolver=None, client=None,
                        method="GET", data=None, referer=None):
    approved = IMAGE_HOSTS if kind == "image" else {PAGE_HOST}
    host = _safe_host(url)
    try:
        target = await resolve_public_https_target(url, resolver=resolver or SystemPublicResolver(), approved_hosts=set(approved))
        if client is None:
            async with httpx.AsyncClient(transport=transport or PinnedAsyncHTTPTransport(target), timeout=50,
                                         follow_redirects=False, trust_env=False) as owned:
                return await _request_once(
                    url, cookie_header=cookie_header, kind=kind, client=owned,
                    resolver=resolver, method=method, data=data, referer=referer,
                )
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
    except ValueError as exc:
        if str(exc) == "hostname_did_not_resolve":
            raise _TransientFetchError("dns_empty") from None
        logger.warning("ZJW fetch rejected: kind=%s host=%s reason=%s", kind, host, str(exc) or "invalid_target")
        raise ZjwQuestionFetchError("fetch_failed") from None
    except httpx.HTTPError as exc:
        logger.warning("ZJW fetch failed: kind=%s host=%s reason=%s", kind, host, type(exc).__name__)
        raise ZjwQuestionFetchError("fetch_failed") from None
    finally:
        if client is not None:
            client.cookies.clear()


def run_fetch(awaitable):
    """在同步上下文中执行异步抓取任务。"""
    return asyncio.run(awaitable)
