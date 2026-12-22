"""组卷网解析版：主调度者按窗口推进异步来源 I/O，不在线程之间共享会话。"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass, field

import httpx

from app.services.imports.limits import MAX_ASSET_BYTES, MAX_QUESTION_IMAGE_BYTES
from app.services.zjw.asset_diagnostics import network_cause, safe_diagnostic
from app.services.zjw.question_cookie import ANSWER_IMAGE_HOST, PAGE_HOST
from app.services.zjw.question_figures import source_image_kind
from app.services.zjw.question_fetch import (
    QuestionFetcher, ZjwQuestionFetchError, _FETCH_TIMEOUT_SECONDS, _IMAGE_POOL_CONCURRENCY, _TransientFetchError,
    _parse_image_url, is_missing_static_image,
)
from app.services.safe_http import PinnedAsyncHTTPTransport

# 题数、在途请求与原始字节分别受限；不把整卷材料提交到后台执行器。
_MAX_WINDOW = 6
_MAX_BYTES = MAX_QUESTION_IMAGE_BYTES + MAX_ASSET_BYTES
_POLL_SECONDS = 0.1
_CHECK_URL = f"https://{PAGE_HOST}/zujuan-api/check_ques_parse"

_Resource = tuple[str, str]
logger = logging.getLogger(__name__)


@dataclass
class QuestionInputs:
    """仅允许读取已完成的资源，禁止缺图后偷偷走同步二次请求。"""

    question: dict
    data: dict[_Resource, bytes | None]
    receipts: dict[_Resource, dict] = field(default_factory=dict, repr=False)

    def receipt_for(self, kind, url):
        return self.receipts.get((kind, url), {})

    def fetch_image(self, url, _header):
        data = self.data["image", url]
        if data is None:
            raise ZjwQuestionFetchError("fetch_failed", request_kind="image", http_status=404, cause_code="http_error")
        return data

    def fetch_answer(self, detail_url, _html, _header):
        return self.data["answer", detail_url]


class ReadySourceWindow:
    """按题键关联依赖，先完成的先交付。Runner 只在主线程的 I/O 时隙运行。

    不在 I/O 期间持数据库锁。调度者在每次 poll 前校验执行权，在取消、失权
    或来源受限后直接关闭窗口，取消并收回所有未完成请求及其连接。
    """

    def __init__(
        self, fetcher: QuestionFetcher, header: str | None, tasks: Sequence[tuple[dict, list[str]]],
        *, job_id=None,
    ) -> None:
        self.job_id = job_id
        self.completed_resources = 0
        self.cache_hits = 0
        self.fetcher = fetcher
        self.runner = asyncio.Runner()
        self.stack = AsyncExitStack()
        self.clients = {}
        self.pending: dict[_Resource, asyncio.Task] = {}
        # 仅静态题图明确 404 可记为 None，未完成的依赖没有键。共享图片按题分别消费。
        self.data: dict[_Resource, bytes | None] = {}
        self.receipts = {}
        self.waiting = [
            (q, [("answer", q["detail_url"]), *(("image", url) for url in images)])
            for q, images in tasks
        ]
        banks = {fetcher._parse_answer_detail_url(q["detail_url"])[0] for q, _ in tasks}
        self.token = fetcher._answer_credentials(header, banks)
        answer_limit = fetcher._answer_prefetch_concurrency()
        self.answer_slots = asyncio.Semaphore(answer_limit)
        self.image_slots = asyncio.Semaphore(_IMAGE_POOL_CONCURRENCY)
        self.maximum = max(answer_limit, _IMAGE_POOL_CONCURRENCY)
        self.total_slots = asyncio.Semaphore(self.maximum)
        self.base_task = None
        self.restricted = asyncio.Event()
        self.first_restriction: ZjwQuestionFetchError | None = None

    async def _connect(self, url: str):
        target = await self.fetcher._resolve_image_host_with_retry(
            url, deadline=asyncio.get_running_loop().time() + _FETCH_TIMEOUT_SECONDS, report_failure=True,
        )
        if target is None:
            raise ZjwQuestionFetchError("fetch_failed", cause_code="dns")
        transport = self.fetcher.transport or PinnedAsyncHTTPTransport(
            target, max_connections=self.maximum, max_keepalive_connections=self.maximum,
        )
        client = await self.stack.enter_async_context(httpx.AsyncClient(
            transport=transport, timeout=_FETCH_TIMEOUT_SECONDS, follow_redirects=False, trust_env=False,
        ))
        return client, target

    async def _pool(self, url: str):
        host = _parse_image_url(url)
        if not host:
            raise ZjwQuestionFetchError("unapproved_target")
        if host not in self.clients:
            self.clients[host] = asyncio.create_task(self._connect(url))
        return await self.clients[host]

    def _diagnose(self, exc, key, started, *, cache_hit=False):
        kind, url = key
        affected = [q for q, deps in self.waiting if key in deps]
        if exc.request_kind == "answer_endpoint":
            affected = [q for q, deps in self.waiting if deps[0][1] not in self.fetcher._answer_cache]
        parsed = _parse_image_url(url) if kind == "image" else None
        if kind == "answer":
            resource, host = "answer_image", ANSWER_IMAGE_HOST
        else:
            resource = "stem_formula" if parsed and source_image_kind(url) == "formula_asset" else "stem_image"
            host = parsed[0] if parsed else None
        exc.asset_diagnostic = safe_diagnostic(
            exc, resource=resource, host=host, affected=affected,
            elapsed_ms=int((time.monotonic() - started) * 1000), cache_hit=cache_hit,
        )
        return exc

    async def _read(self, key: _Resource) -> bytes | None:
        kind, url = key
        async with self.answer_slots if kind == "answer" else self.image_slots, self.total_slots:
            if self.first_restriction is not None:
                raise self.first_restriction
            started = time.monotonic()
            try:
                data = await self._fetch(kind, url)
                # 每个成功取回的依赖计一次，共用资源和 HTTP 重试不重复计数。
                self.completed_resources += 1
                if self.receipts[key]["cache_hit"]:
                    self.cache_hits += 1
                return data
            except ZjwQuestionFetchError as exc:
                if kind == "image" and is_missing_static_image(exc, url):
                    return None
                # 共用连接/基址任务可能把同一异常传播给多题；创建副本避免互相覆盖。
                error = ZjwQuestionFetchError(
                    exc.code, request_kind=exc.request_kind, http_status=exc.http_status,
                    cause_code=exc.cause_code, content_type=exc.content_type,
                    response_bytes=exc.response_bytes, attempt_number=exc.attempt_number,
                    restriction_reason=exc.restriction_reason,
                )
                self._diagnose(error, key, started)
                if exc.code in {"source_restricted", "rate_limited"} and self.first_restriction is None:
                    self.first_restriction = error
                    self.restricted.set()
                raise error from None
            except (_TransientFetchError, OSError, TimeoutError, httpx.HTTPError) as exc:
                error = ZjwQuestionFetchError(
                    "fetch_failed", cause_code=getattr(exc, "reason", None) or network_cause(exc),
                    request_kind="image", http_status=getattr(exc, "http_status", None),
                    content_type=getattr(exc, "content_type", None),
                )
                raise self._diagnose(error, key, started) from None

    async def _fetch(self, kind: str, url: str) -> bytes:
        receipt = {"affected": [q for q, deps in self.waiting if (kind, url) in deps], "cache_hit": False}
        self.receipts[kind, url] = receipt
        if kind == "image":
            cached = self.fetcher._lookup_cached_image(url)
            if cached is not None:
                receipt["cache_hit"] = True
                return cached
            client, target = await self._pool(url)
            data = await self.fetcher._fetch_image_on_client(
                client, url, target=target, cancel_requested=self.restricted.is_set, receipt=receipt,
                cookie_header=self.fetcher._image_cookie(url, None),
            )
            self.fetcher._remember_image(url, data)
            return data
        if url in self.fetcher._answer_cache:
            receipt["cache_hit"] = True
            return self.fetcher._answer_cache[url]
        bank, question = self.fetcher._parse_answer_detail_url(url)
        if self.base_task is None:
            self.base_task = asyncio.create_task(self.fetcher._ensure_answer_base())
        try:
            base = await self.base_task
        except ZjwQuestionFetchError as exc:
            exc.request_kind = "answer_endpoint"
            raise
        try:
            page_client, page_target = await self._pool(_CHECK_URL)
        except ZjwQuestionFetchError as exc:
            # 未发出授权请求，不得把 DNS/安全校验失败当成答案图片失败。
            raise ZjwQuestionFetchError(
                exc.code, cause_code=exc.cause_code, request_kind="json", http_status=exc.http_status,
            ) from None
        answer_client, answer_target = await self._pool(base)
        if self.first_restriction is not None:
            raise self.first_restriction
        answer = await self.fetcher._fetch_answer_on_clients(
            url, bank, question, user_token=self.token, answer_base=base,
            page_client=page_client, page_target=page_target, check_url=_CHECK_URL,
            answer_client=answer_client, answer_target=answer_target, cancel_requested=self.restricted.is_set,
            receipt=receipt,
        )
        self.fetcher._remember_answer(url, answer)
        return answer

    async def _poll(self, limit: int) -> list[QuestionInputs]:
        window = self.waiting[:_MAX_WINDOW]
        # 按来源题序为尚未获知大小的响应预留最大字节，同一依赖仅一次在途。
        remaining = _MAX_BYTES - sum(len(data) for data in self.data.values() if data is not None) - len(self.pending) * MAX_ASSET_BYTES
        for _, resources in window:
            for key in resources:
                if key in self.pending or key in self.data:
                    continue
                if remaining < MAX_ASSET_BYTES or len(self.pending) >= self.maximum:
                    break
                self.pending[key] = asyncio.create_task(self._read(key))
                remaining -= MAX_ASSET_BYTES
        ready = [q for q, deps in window if all(key in self.data for key in deps)]
        if self.pending:
            await asyncio.wait(
                self.pending.values(), timeout=0 if ready and limit else _POLL_SECONDS,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if self.first_restriction is not None:
                raise self.first_restriction
            for key, task in list(self.pending.items()):
                if task.done():
                    self.data[key] = task.result()
                    del self.pending[key]
        elif not ready and window:
            error = ZjwQuestionFetchError("response_too_large", cause_code="window_budget")
            error.asset_diagnostic = safe_diagnostic(error, resource="window", affected=[window[0][0]])
            raise error
        result = []
        for question, deps in window:
            if len(result) >= limit:
                break
            if all(key in self.data for key in deps):
                result.append(QuestionInputs(
                    question, {key: self.data[key] for key in deps},
                    {key: self.receipts[key] for key in deps if key in self.receipts},
                ))
                self.waiting.remove((question, deps))
        if result:
            keep = {key for _, deps in self.waiting[:_MAX_WINDOW] for key in deps}
            self.data = {key: value for key, value in self.data.items() if key in keep}
            self.receipts = {key: value for key, value in self.receipts.items() if key in keep or key in self.pending}
        return result

    def poll(self, limit: int) -> list[QuestionInputs]:
        try:
            return self.runner.run(self._poll(limit))
        except (_TransientFetchError, OSError, TimeoutError, httpx.HTTPError):
            raise ZjwQuestionFetchError("fetch_failed") from None

    async def _close(self):
        pending = [*self.pending.values(), *self.clients.values()]
        if self.base_task is not None:
            pending.append(self.base_task)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)
        await self.stack.aclose()

    def close(self):
        try:
            self.runner.run(self._close())
        finally:
            self.runner.close()
            if self.completed_resources:
                logger.info(
                    "ZJW resource cache job=%s hits=%d total=%d hit_rate=%.4f",
                    self.job_id, self.cache_hits, self.completed_resources, self.cache_hits / self.completed_resources,
                )
