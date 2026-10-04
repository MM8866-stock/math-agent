"""Localize ZJW HTML assets before Playwright rendering."""

from __future__ import annotations

import asyncio
import base64
import builtins
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
import hashlib
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
import fitz
import httpx
from bs4 import BeautifulSoup, Tag

from app.services.safe_http import (
    PinnedAsyncHTTPTransport,
    PublicResolver,
    ResolvedHttpsTarget,
    SystemPublicResolver,
    resolve_public_https_target,
)
from app.services.zjw.html_sanitizer import (
    MISSING_ASSET_ATTR,
    MISSING_ASSET_REASON_ATTR,
    MISSING_ASSET_REASONS,
    is_allowed_asset_url,
    sanitize_html_fragment,
)
from app.services.zjw.url_rules import APPROVED_ASSET_HOSTS


class ZjwAssetLocalizationError(ValueError):
    """Raised when a render asset cannot be localized safely."""


class ZjwAssetLocalizationCancelled(ZjwAssetLocalizationError):
    """Raised when a cancelled import stops asset inlining."""


class _InlineBudgetExceeded(ZjwAssetLocalizationError):
    """Raised when an aggregate inlining resource limit is exhausted."""


class _InlineDeadlineExceeded(ZjwAssetLocalizationError):
    """Raised when the aggregate inlining deadline is exhausted."""


@dataclass
class _DownloadTally:
    """Bytes received by one default fetch, including failed responses."""

    received_bytes: int = 0


@dataclass(frozen=True)
class _BatchFetchResult:
    """Per-URL outcomes of one shared-connection asset batch."""

    results: dict[str, "FetchedAsset | Exception"]
    received_bytes: int


class _BatchBudget:
    """Reservation accounting so concurrent fetches cannot exceed the byte cap.

    单事件循环内这些方法不含 await，读写因此是原子的：调用方先预留额度，请求结束时
    用实际接收字节结算。不变量是「已结算字节 + 在途预留 <= limit」。
    """

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._reserved = 0
        self._received = 0

    def reserve(self, wanted: int) -> int:
        """预留内联资源预算，预算耗尽时抛错并返回实际获批字节数。"""
        available = self._limit - self._received - self._reserved
        if available <= 0:
            raise _InlineBudgetExceeded("inline asset total budget exceeded")
        granted = min(wanted, available)
        self._reserved += granted
        return granted

    def settle(self, granted: int, received: int) -> None:
        """结算预留：把预留量转为实际接收字节数。"""
        self._reserved -= granted
        self._received += received

    @property
    def received_bytes(self) -> int:
        """返回已接收的内联资源字节数。"""
        return self._received


_FATAL_ASSET_ERRORS = (
    _InlineBudgetExceeded,
    _InlineDeadlineExceeded,
    ZjwAssetLocalizationCancelled,
)

# 仓库未声明 ruff 目标版本，BaseExceptionGroup 需经 builtins 引用才不会被判为未定义。
_BASE_EXCEPTION_GROUP = builtins.BaseExceptionGroup


def _first_fatal_asset_error(error: BaseException) -> BaseException | None:
    """Return the first fatal inlining failure inside a possibly nested group."""

    if isinstance(error, _FATAL_ASSET_ERRORS):
        return error
    if isinstance(error, _BASE_EXCEPTION_GROUP):
        for nested in error.exceptions:
            found = _first_fatal_asset_error(nested)
            if found is not None:
                return found
    return None


AssetDownloader = Callable[[str], bytes]
InlineAssetFetcher = Callable[[str], "FetchedAsset"]

# 题图被嵌入 HTML 后会有 base64 膨胀；限制原始下载、最终 data URI 和总工作时间。
DEFAULT_INLINE_ASSET_TIMEOUT_SECONDS = 10.0
MAX_INLINE_TOTAL_SECONDS = 120.0
MAX_INLINE_ASSET_BYTES = 2 * 1024 * 1024
MAX_INLINE_TOTAL_BYTES = 48 * 1024 * 1024
MAX_INLINE_RENDER_BYTES = 64 * 1024 * 1024
MAX_INLINE_IMAGE_REFERENCES = 200
MAX_INLINE_UNIQUE_ASSETS = 160
MAX_INLINE_IMAGE_PIXELS = 16_000_000
# 同一静态主机上的小图片靠连接复用与有界并发取回，避免逐张握手拖长整批时间。
MAX_INLINE_ASSET_CONCURRENCY = 6
ALLOWED_ASSET_MEDIA_TYPES = {
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}


@dataclass(frozen=True)
class LocalizedAsset:
    """One downloaded asset used by a normalized paper or preview."""

    source_url: str
    relative_path: str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class LocalizedHtml:
    """Sanitized HTML with image URLs rewritten to local assets."""

    html: str
    assets: list[LocalizedAsset] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def manifest(self) -> dict:
        """Return a stable JSON-serializable asset manifest."""

        return {
            "assets": [
                {
                    "source_url": _redacted(asset.source_url),
                    "relative_path": asset.relative_path,
                    "sha256": asset.sha256,
                    "byte_size": asset.byte_size,
                }
                for asset in self.assets
            ],
            "warnings": self.warnings,
        }


def localize_html_assets(
    html: str,
    *,
    base_url: str | None,
    asset_dir: Path,
    storage_root: Path,
    downloader: AssetDownloader | None = None,
    fail_on_missing: bool = True,
) -> LocalizedHtml:
    """Sanitize HTML, download same-site images, and rewrite ``img`` tags."""

    _require_inside(asset_dir, storage_root)
    sanitized = sanitize_html_fragment(html, base_url=base_url)
    soup = BeautifulSoup(sanitized.html, "html.parser")
    asset_dir.mkdir(parents=True, exist_ok=True)

    fetch = downloader or _download_asset
    localized_by_url: dict[str, LocalizedAsset] = {}
    missing_urls: set[str] = set()
    warnings = list(sanitized.warnings)

    for source_url in sanitized.asset_urls:
        if source_url in localized_by_url:
            continue
        try:
            payload = fetch(source_url)
            localized = _write_asset(source_url, payload, asset_dir=asset_dir)
        except Exception as exc:
            warning = f"asset_localize_failed:{_redacted(source_url)}"
            if fail_on_missing:
                raise ZjwAssetLocalizationError(warning) from exc
            warnings.append(warning)
            localized = _write_missing_asset_placeholder(source_url, asset_dir=asset_dir)
            missing_urls.add(source_url)
        localized_by_url[source_url] = localized

    for image_index, img in enumerate(soup.find_all("img"), start=1):
        # sanitizer 拒绝或缺失的 src 必须计为缺图，不能被静默跳过。
        if str(img.get(MISSING_ASSET_ATTR) or "").strip().lower() == "true":
            missing_key = f"sanitized-image/{image_index}"
            warning = f"asset_localize_blocked:{missing_key}"
            if fail_on_missing:
                raise ZjwAssetLocalizationError(warning)
            warnings.append(warning)
            missing_urls.add(missing_key)
            _mark_missing_asset_placeholder(img, missing_key, asset_dir, localized_by_url)
            continue
        src = str(img.get("src") or "").strip()
        if not src:
            continue
        resolved = urljoin(base_url, src) if base_url else src
        localized = localized_by_url.get(resolved)
        if localized:
            img["src"] = localized.relative_path
            if resolved in missing_urls:
                _mark_missing_img(img, reason="fetch_failed")

    return LocalizedHtml(
        html=str(soup),
        assets=list(localized_by_url.values()),
        warnings=warnings,
    )


def _mark_missing_asset_placeholder(
    img: Tag,
    key: str,
    asset_dir: Path,
    localized_by_url: dict[str, LocalizedAsset],
) -> None:
    """Point one rejected image at a local placeholder asset."""

    localized = localized_by_url.get(key)
    if localized is None:
        localized = _write_missing_asset_placeholder(key, asset_dir=asset_dir)
        localized_by_url[key] = localized
    img["src"] = localized.relative_path
    _mark_missing_img(img, reason="unsupported_url")


def _download_asset(url: str) -> bytes:
    """Compatibility downloader backed by the same pinned transport as inlining."""

    _, payload = _validated_fetched_asset(_fetch_inline_asset(url))
    return payload


def _write_asset(source_url: str, payload: bytes, *, asset_dir: Path) -> LocalizedAsset:
    digest = hashlib.sha256(payload).hexdigest()
    suffix = _safe_asset_suffix(source_url)
    filename = f"{digest[:24]}{suffix}"
    target = asset_dir / filename
    _require_inside(target, asset_dir)
    target.write_bytes(payload)
    return LocalizedAsset(
        source_url=source_url,
        relative_path=f"assets/{filename}",
        sha256=digest,
        byte_size=len(payload),
    )


def _write_missing_asset_placeholder(source_url: str, *, asset_dir: Path) -> LocalizedAsset:
    payload = _missing_asset_svg(source_url)
    digest = hashlib.sha256(payload).hexdigest()
    filename = f"missing-{digest[:24]}.svg"
    target = asset_dir / filename
    _require_inside(target, asset_dir)
    target.write_bytes(payload)
    return LocalizedAsset(
        source_url=source_url,
        relative_path=f"assets/{filename}",
        sha256=digest,
        byte_size=len(payload),
    )


def _missing_asset_svg(source_url: str) -> bytes:
    url_digest = hashlib.sha256(source_url.encode("utf-8")).hexdigest()[:12]
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="480" height="120" viewBox="0 0 480 120">
  <rect width="480" height="120" fill="#f8fafc" stroke="#94a3b8" stroke-dasharray="8 6"/>
  <text x="24" y="54" font-family="Arial, sans-serif" font-size="18" fill="#334155">image unavailable</text>
  <text x="24" y="84" font-family="Arial, sans-serif" font-size="13" fill="#64748b">asset {url_digest}</text>
</svg>
""".encode("utf-8")


def _safe_asset_suffix(url: str) -> str:
    suffix = Path(urlsplit(url).path).suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
        return suffix
    return ".bin"


def _require_inside(path: Path, base: Path) -> None:
    resolved = path.resolve()
    resolved_base = base.resolve()
    if resolved != resolved_base and resolved_base not in resolved.parents:
        raise ZjwAssetLocalizationError("ZJW asset path escaped storage root")


@dataclass(frozen=True)
class FetchedAsset:
    """One validated image payload fetched for inlining."""

    content: bytes
    media_type: str


@dataclass(frozen=True)
class InlinedAsset:
    """One image rewritten into a ``data:`` URI inside render HTML."""

    source_url: str
    media_type: str
    sha256: str
    byte_size: int


@dataclass(frozen=True)
class InlinedHtml:
    """Render HTML whose images no longer need any network access."""

    html: str
    assets: list[InlinedAsset] = field(default_factory=list)
    # 为避免签名 query 落库，此处只保存 host + path 的脱敏标识。
    missing_source_urls: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    render_byte_size: int = 0

    @property
    def manifest(self) -> dict:
        """Return a stable JSON-serializable inline summary."""

        return {
            "mode": "data_uri",
            "inlined_count": len(self.assets),
            "missing_count": len(self.missing_source_urls),
            "total_byte_size": sum(asset.byte_size for asset in self.assets),
            "render_byte_size": self.render_byte_size,
            "assets": [
                {
                    "source_url": asset.source_url,
                    "media_type": asset.media_type,
                    "sha256": asset.sha256,
                    "byte_size": asset.byte_size,
                }
                for asset in self.assets
            ],
            "missing_source_urls": list(self.missing_source_urls),
            "warnings": self.warnings,
        }


class SafeAssetFetcher:
    """Synchronously expose an HTTPS-only, public-IP-pinned image fetcher."""

    def __init__(
        self,
        *,
        resolver: PublicResolver | None = None,
        timeout_seconds: float = DEFAULT_INLINE_ASSET_TIMEOUT_SECONDS,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("inline asset timeout must be positive")
        self._resolver = resolver or SystemPublicResolver()
        self._timeout_seconds = float(timeout_seconds)

    def __call__(
        self,
        url: str,
        *,
        deadline: float | None = None,
        max_bytes: int | None = None,
        validate_payload: bool = True,
        _tally: _DownloadTally | None = None,
    ) -> FetchedAsset:
        return _run_asset_coroutine(
            self.fetch(
                url,
                deadline=deadline,
                max_bytes=max_bytes,
                validate_payload=validate_payload,
                _tally=_tally,
            )
        )

    async def fetch(
        self,
        url: str,
        *,
        deadline: float | None = None,
        max_bytes: int | None = None,
        validate_payload: bool = True,
        _tally: _DownloadTally | None = None,
    ) -> FetchedAsset:
        """Fetch one image within a deadline that covers DNS through body read."""

        now = time.monotonic()
        effective_deadline = now + self._timeout_seconds if deadline is None else deadline
        remaining_seconds = effective_deadline - now
        if remaining_seconds <= 0:
            raise _InlineDeadlineExceeded("inline asset deadline exceeded")
        request_timeout = min(self._timeout_seconds, remaining_seconds)
        remaining_bytes = MAX_INLINE_TOTAL_BYTES if max_bytes is None else max_bytes
        if remaining_bytes <= 0:
            raise _InlineBudgetExceeded("inline asset total budget exceeded")
        tally = _tally if _tally is not None else _DownloadTally()
        try:
            return await asyncio.wait_for(
                self._fetch_alone(
                    url,
                    timeout_seconds=request_timeout,
                    remaining_bytes=remaining_bytes,
                    validate_payload=validate_payload,
                    tally=tally,
                ),
                timeout=request_timeout,
            )
        except TimeoutError as exc:
            raise _InlineDeadlineExceeded("inline asset fetch timed out") from exc

    async def _fetch_alone(
        self,
        url: str,
        *,
        timeout_seconds: float,
        remaining_bytes: int,
        validate_payload: bool,
        tally: _DownloadTally,
    ) -> FetchedAsset:
        if not is_allowed_asset_url(url):
            raise ZjwAssetLocalizationError("inline asset URL is not allowed")
        target = await self._resolve(url)
        transport = PinnedAsyncHTTPTransport(target)
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(timeout_seconds),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            return await self._fetch_with_client(
                client,
                target.url,
                remaining_bytes=remaining_bytes,
                validate_payload=validate_payload,
                tally=tally,
            )

    async def _resolve(self, url: str) -> ResolvedHttpsTarget:
        target = await resolve_public_https_target(
            url,
            resolver=self._resolver,
            approved_hosts=set(APPROVED_ASSET_HOSTS),
        )
        if target.hostname != _host_of(url):
            raise ZjwAssetLocalizationError("inline asset host mismatch")
        return target

    async def fetch_many(
        self,
        urls: Sequence[str],
        *,
        deadline: float,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> _BatchFetchResult:
        """Fetch many assets, reusing one pinned TLS session per approved host.

        公式图是同一静态主机上的大量小文件；逐张新建连接会让 DNS 与 TLS 握手成为
        主导成本。这里按主机解析一次、复用连接并有界并发，仍对每张图执行同样的
        重定向、大小、编码与类型校验。全局预算或期限耗尽时向上抛出，不做降级。
        """

        unique_urls = list(dict.fromkeys(urls))
        results: dict[str, FetchedAsset | Exception] = {}
        by_host: dict[str, list[str]] = {}
        for url in unique_urls:
            if not is_allowed_asset_url(url):
                results[url] = ZjwAssetLocalizationError("inline asset URL is not allowed")
                continue
            by_host.setdefault(_host_of(url), []).append(url)

        semaphore = asyncio.Semaphore(MAX_INLINE_ASSET_CONCURRENCY)
        budget = _BatchBudget(MAX_INLINE_TOTAL_BYTES)
        for host_urls in by_host.values():
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                raise _InlineDeadlineExceeded("inline asset deadline exceeded")
            if cancel_requested is not None and cancel_requested():
                raise ZjwAssetLocalizationCancelled("inline assets cancelled")
            # DNS 解析同样受总期限约束：DoH/系统解析卡死不得拖过整卷预算。
            resolve_timeout = min(self._timeout_seconds, remaining_seconds)
            try:
                target = await asyncio.wait_for(
                    self._resolve(host_urls[0]),
                    timeout=resolve_timeout,
                )
            except TimeoutError as exc:
                raise _InlineDeadlineExceeded("inline asset resolve timed out") from exc
            except (ValueError, OSError) as exc:
                # 解析失败（无地址、私网应答等）按缺图记录，不泄露细节。
                for url in host_urls:
                    results[url] = exc
                continue
            transport = PinnedAsyncHTTPTransport(
                target,
                max_connections=MAX_INLINE_ASSET_CONCURRENCY,
                max_keepalive_connections=MAX_INLINE_ASSET_CONCURRENCY,
            )
            async with httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(self._timeout_seconds),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                try:
                    # 任一请求出现致命错误（预算/期限/取消）时，TaskGroup 立即取消同批
                    # 其余请求，避免致命条件被拖到整批结束才传播。
                    async with asyncio.TaskGroup() as group:
                        tasks = [
                            group.create_task(
                                self._fetch_one_of_batch(
                                    client,
                                    url,
                                    deadline=deadline,
                                    cancel_requested=cancel_requested,
                                    budget=budget,
                                    semaphore=semaphore,
                                )
                            )
                            for url in host_urls
                        ]
                except _BASE_EXCEPTION_GROUP as group_error:
                    fatal = _first_fatal_asset_error(group_error)
                    if fatal is not None:
                        raise fatal from group_error
                    raise
            for task in tasks:
                url, result = task.result()
                results[url] = result
        return _BatchFetchResult(
            results=results,
            received_bytes=budget.received_bytes,
        )

    async def _fetch_one_of_batch(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        deadline: float,
        cancel_requested: Callable[[], bool] | None,
        budget: _BatchBudget,
        semaphore: asyncio.Semaphore,
    ) -> tuple[str, FetchedAsset | Exception]:
        async with semaphore:
            if cancel_requested is not None and cancel_requested():
                raise ZjwAssetLocalizationCancelled("inline assets cancelled")
            remaining_seconds = deadline - time.monotonic()
            if remaining_seconds <= 0:
                raise _InlineDeadlineExceeded("inline asset deadline exceeded")
            request_timeout = min(self._timeout_seconds, remaining_seconds)
            # 先为本请求预留额度，保证「已完成字节 + 在途预留」永不超过总预算。
            granted = budget.reserve(MAX_INLINE_ASSET_BYTES)
            tally = _DownloadTally()
            try:
                fetched = await asyncio.wait_for(
                    self._fetch_with_client(
                        client,
                        url,
                        remaining_bytes=granted,
                        validate_payload=True,
                        tally=tally,
                    ),
                    timeout=request_timeout,
                )
            except (
                _InlineBudgetExceeded,
                _InlineDeadlineExceeded,
                ZjwAssetLocalizationCancelled,
            ):
                raise
            except TimeoutError as exc:
                if time.monotonic() >= deadline:
                    raise _InlineDeadlineExceeded(
                        "inline asset deadline exceeded"
                    ) from exc
                if cancel_requested is not None and cancel_requested():
                    raise ZjwAssetLocalizationCancelled("inline assets cancelled") from exc
                return url, exc
            except Exception as exc:  # noqa: BLE001 - 逐张失败按缺图记录
                if cancel_requested is not None and cancel_requested():
                    raise ZjwAssetLocalizationCancelled("inline assets cancelled") from exc
                return url, exc
            finally:
                budget.settle(granted, tally.received_bytes)
            return url, fetched

    async def _fetch_with_client(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        remaining_bytes: int,
        validate_payload: bool,
        tally: _DownloadTally,
    ) -> FetchedAsset:
        headers = {
            "Accept": "image/png,image/jpeg,image/gif,image/webp;q=0.9",
            "Accept-Encoding": "identity",
            "User-Agent": "MathAgent-ZJW-Asset/1.0",
        }
        async with client.stream(
            "GET",
            url,
            auth=None,
            headers=headers,
            follow_redirects=False,
        ) as response:
            # 静态公式 URL 本身是确定地址；禁重定向可避免重定向链绕过 IP 钉扎。
            if response.is_redirect:
                raise ZjwAssetLocalizationError("inline asset redirect is not allowed")
            response.raise_for_status()
            content_encoding = response.headers.get("content-encoding", "identity").lower()
            if content_encoding not in {"", "identity"}:
                raise ZjwAssetLocalizationError("inline asset compression is not allowed")
            media_type = _validated_media_type(response.headers.get("content-type", ""))
            declared = response.headers.get("content-length")
            if declared is not None:
                try:
                    declared_size = int(declared)
                except ValueError as exc:
                    raise ZjwAssetLocalizationError(
                        "inline asset invalid content length"
                    ) from exc
                if declared_size < 1:
                    raise ZjwAssetLocalizationError("inline asset invalid content length")
                if declared_size > MAX_INLINE_ASSET_BYTES:
                    raise ZjwAssetLocalizationError("inline asset too large")
                if declared_size > remaining_bytes:
                    raise _InlineBudgetExceeded("inline asset total budget exceeded")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                tally.received_bytes += len(chunk)
                next_size = len(body) + len(chunk)
                if next_size > remaining_bytes:
                    raise _InlineBudgetExceeded("inline asset total budget exceeded")
                if next_size > MAX_INLINE_ASSET_BYTES:
                    raise ZjwAssetLocalizationError("inline asset too large")
                body.extend(chunk)
        fetched = FetchedAsset(content=bytes(body), media_type=media_type)
        if validate_payload:
            _validated_fetched_asset(fetched)
        return fetched


def inline_html_assets(
    html: str,
    *,
    base_url: str | None,
    fetcher: InlineAssetFetcher | None = None,
    cancel_requested: Callable[[], bool] | None = None,
) -> InlinedHtml:
    """Rewrite permitted images into bounded ``data:`` URIs for offline rendering.

    所有远程请求都由 ``SafeAssetFetcher`` 经过公网 IP 钉扎后取回；渲染器始终
    只接收 ``data:`` 图片。通用函数保留缺图占位与事实记录，标准 PDF 阶段会将
    任意缺图升级为可重试失败，避免发布公式不完整的 PDF。
    """

    deadline = time.monotonic() + MAX_INLINE_TOTAL_SECONDS
    soup = BeautifulSoup(html or "", "html.parser")
    images = list(soup.find_all("img"))
    if len(images) > MAX_INLINE_IMAGE_REFERENCES:
        raise ZjwAssetLocalizationError("too many inline image references")
    render_byte_size = len(str(soup).encode("utf-8"))
    if render_byte_size > MAX_INLINE_RENDER_BYTES:
        raise _InlineBudgetExceeded("inline render budget exceeded")

    # Only the production default receives budget keywords. Injected fakes keep the
    # historical single-positional-argument callable contract.
    safe_fetcher = SafeAssetFetcher() if fetcher is None else None
    fetch = fetcher if fetcher is not None else safe_fetcher
    if fetch is None:  # pragma: no cover - keeps the type narrowing explicit
        raise ZjwAssetLocalizationError("inline asset fetcher is unavailable")
    inlined_by_url: dict[str, InlinedAsset] = {}
    data_uri_by_url: dict[str, str] = {}
    requested_urls: set[str] = set()
    missing_keys: set[str] = set()
    missing_source_urls: list[str] = []
    warnings: list[str] = []

    # 默认取图先按主机收集待取 URL，用一条复用连接批量取回；注入 fetcher 的调用方
    # （测试与兼容路径）保持逐张调用的原有行为。
    prefetched: dict[str, FetchedAsset | Exception] = {}
    if safe_fetcher is not None:
        pending = _collect_pending_asset_urls(images, base_url=base_url)
        if pending:
            batch = _run_asset_coroutine(
                safe_fetcher.fetch_many(
                    pending,
                    deadline=deadline,
                    cancel_requested=cancel_requested,
                )
            )
            prefetched = batch.results
            downloaded_bytes = batch.received_bytes
        else:
            downloaded_bytes = 0
    else:
        downloaded_bytes = 0

    def ensure_deadline() -> None:
        if time.monotonic() >= deadline:
            raise _InlineDeadlineExceeded("inline asset deadline exceeded")

    def replace_img_src(img: Tag, source: str, *, missing_reason: str | None = None) -> None:
        nonlocal render_byte_size

        old_tag_size = len(str(img).encode("utf-8"))
        img["src"] = source
        if missing_reason is not None:
            _mark_missing_img(img, reason=missing_reason)
        new_tag_size = len(str(img).encode("utf-8"))
        next_render_size = render_byte_size - old_tag_size + new_tag_size
        if next_render_size > MAX_INLINE_RENDER_BYTES:
            raise _InlineBudgetExceeded("inline render budget exceeded")
        render_byte_size = next_render_size

    def ensure_data_uri_fits(img: Tag, data_uri_size: int) -> None:
        """Reject an obvious overflow before allocating the base64 string."""

        nonlocal render_byte_size

        if data_uri_size > MAX_INLINE_RENDER_BYTES:
            raise _InlineBudgetExceeded("inline render budget exceeded")
        old_tag_size = len(str(img).encode("utf-8"))
        old_src = img.attrs.get("src")
        had_src = "src" in img.attrs
        img["src"] = ""
        empty_src_tag_size = len(str(img).encode("utf-8"))
        if had_src:
            img.attrs["src"] = old_src
        else:
            del img.attrs["src"]
        projected_size = (
            render_byte_size - old_tag_size + empty_src_tag_size + data_uri_size
        )
        if projected_size > MAX_INLINE_RENDER_BYTES:
            raise _InlineBudgetExceeded("inline render budget exceeded")

    def mark_missing(
        img: Tag,
        key: str,
        source: str,
        warning: str,
        *,
        reason: str,
        redacted_source: str | None = None,
    ) -> None:
        placeholder = _missing_asset_data_uri(source)
        replace_img_src(img, placeholder, missing_reason=reason)
        if key not in missing_keys:
            missing_keys.add(key)
            missing_source_urls.append(redacted_source or _redacted(source))
            warnings.append(warning)

    for image_index, img in enumerate(images, start=1):
        ensure_deadline()
        if cancel_requested is not None and cancel_requested():
            raise ZjwAssetLocalizationCancelled("inline assets cancelled")

        marker = str(img.get(MISSING_ASSET_ATTR) or "").strip().lower()
        if marker == "true":
            marker_reason = str(img.get(MISSING_ASSET_REASON_ATTR) or "").strip().lower()
            if marker_reason not in MISSING_ASSET_REASONS:
                marker_reason = "missing_src"
            safe_source = f"sanitized-image:{marker_reason}:{image_index}"
            mark_missing(
                img,
                f"sanitized:{image_index}",
                safe_source,
                f"inline_asset_sanitizer_rejected:{marker_reason}",
                reason=marker_reason,
                redacted_source=f"sanitized-image/{marker_reason}/{image_index}",
            )
            continue

        raw_src = str(img.get("src") or "").strip()
        if not raw_src:
            safe_source = f"missing-image-source:{image_index}"
            mark_missing(
                img,
                f"missing-src:{image_index}",
                safe_source,
                "inline_asset_missing_source",
                reason="missing_src",
                redacted_source=f"missing-image-source/{image_index}",
            )
            continue
        if raw_src.lower().startswith("data:"):
            source_digest = hashlib.sha256(raw_src.encode("utf-8")).hexdigest()
            safe_source = f"embedded-data-uri:{source_digest}"
            mark_missing(
                img,
                f"data:{source_digest}",
                safe_source,
                "inline_asset_embedded_data_uri",
                reason="unsafe_scheme",
                redacted_source=f"embedded-data-uri/{source_digest[:12]}",
            )
            continue

        resolved = _normalized_asset_url(raw_src, base_url=base_url)
        if not is_allowed_asset_url(resolved):
            mark_missing(
                img,
                resolved,
                resolved,
                f"inline_asset_blocked:{_redacted(resolved)}",
                reason="unsupported_url",
            )
            continue
        if resolved in data_uri_by_url:
            data_uri = data_uri_by_url[resolved]
            ensure_data_uri_fits(img, len(data_uri))
            replace_img_src(img, data_uri)
            continue
        if resolved in missing_keys:
            mark_missing(
                img,
                resolved,
                resolved,
                f"inline_asset_failed:{_redacted(resolved)}",
                reason="fetch_failed",
            )
            continue

        if len(requested_urls) >= MAX_INLINE_UNIQUE_ASSETS:
            raise ZjwAssetLocalizationError("too many inline image URLs")
        requested_urls.add(resolved)
        remaining_bytes = MAX_INLINE_TOTAL_BYTES - downloaded_bytes
        if remaining_bytes <= 0:
            raise _InlineBudgetExceeded("inline asset total budget exceeded")

        try:
            if safe_fetcher is not None:
                # 默认路径复用批量取回的同一份 payload，不再逐张发起第二次请求。
                outcome = prefetched.get(resolved)
                if outcome is None:
                    raise ZjwAssetLocalizationError("inline asset was not prefetched")
                if isinstance(outcome, Exception):
                    raise outcome
                fetched = outcome
            else:
                fetched = fetch(resolved)
                downloaded_bytes += len(_fetched_payload_bytes(fetched))
            if downloaded_bytes > MAX_INLINE_TOTAL_BYTES:
                raise _InlineBudgetExceeded("inline asset total budget exceeded")
            ensure_deadline()
            if cancel_requested is not None and cancel_requested():
                raise ZjwAssetLocalizationCancelled("inline assets cancelled")
            media_type, payload = _validated_fetched_asset(fetched)
            ensure_deadline()
            data_uri_size = len(f"data:{media_type};base64,") + 4 * (
                (len(payload) + 2) // 3
            )
            ensure_data_uri_fits(img, data_uri_size)
            encoded = base64.b64encode(payload).decode("ascii")
            data_uri = f"data:{media_type};base64,{encoded}"
        except (
            _InlineBudgetExceeded,
            _InlineDeadlineExceeded,
            ZjwAssetLocalizationCancelled,
        ):
            raise
        except Exception as exc:
            if downloaded_bytes > MAX_INLINE_TOTAL_BYTES:
                raise _InlineBudgetExceeded(
                    "inline asset total budget exceeded"
                ) from exc
            ensure_deadline()
            mark_missing(
                img,
                resolved,
                resolved,
                f"inline_asset_failed:{_redacted(resolved)}",
                reason="fetch_failed",
            )
            continue

        inlined_by_url[resolved] = InlinedAsset(
            source_url=_redacted(resolved),
            media_type=media_type,
            sha256=hashlib.sha256(payload).hexdigest(),
            byte_size=len(payload),
        )
        data_uri_by_url[resolved] = data_uri
        replace_img_src(img, data_uri)

    rendered_html = str(soup)
    final_render_byte_size = len(rendered_html.encode("utf-8"))
    if final_render_byte_size > MAX_INLINE_RENDER_BYTES:
        raise _InlineBudgetExceeded("inline render budget exceeded")
    return InlinedHtml(
        html=rendered_html,
        assets=list(inlined_by_url.values()),
        missing_source_urls=missing_source_urls,
        warnings=warnings,
        render_byte_size=final_render_byte_size,
    )


def _fetch_inline_asset(url: str) -> FetchedAsset:
    """Fetch one asset through the safe default transport."""

    return SafeAssetFetcher()(url)


def _run_asset_coroutine(awaitable) -> FetchedAsset:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(awaitable)
    awaitable.close()
    raise ZjwAssetLocalizationError("inline asset fetch cannot run inside an event loop")


def _fetched_payload_bytes(fetched: FetchedAsset) -> bytes:
    try:
        payload = fetched.content
    except AttributeError as exc:
        raise ZjwAssetLocalizationError("inline asset payload is missing") from exc
    if not isinstance(payload, bytes):
        raise ZjwAssetLocalizationError("inline asset payload must be bytes")
    return payload


def _validated_fetched_asset(fetched: FetchedAsset) -> tuple[str, bytes]:
    payload = _fetched_payload_bytes(fetched)
    media_type = _validated_media_type(fetched.media_type)
    if not payload or len(payload) > MAX_INLINE_ASSET_BYTES:
        raise ZjwAssetLocalizationError("inline asset invalid size")
    _validate_image_payload(payload, media_type)
    return media_type, payload


def _validated_media_type(content_type: str) -> str:
    if not isinstance(content_type, str):
        raise ZjwAssetLocalizationError("inline asset media type not allowed")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type not in ALLOWED_ASSET_MEDIA_TYPES:
        raise ZjwAssetLocalizationError("inline asset media type not allowed")
    return media_type


def _validate_image_payload(payload: bytes, media_type: str) -> None:
    dimensions = _image_dimensions(payload, media_type)
    if dimensions is None:
        raise ZjwAssetLocalizationError("inline asset image payload is invalid")
    width, height = dimensions
    if width < 1 or height < 1 or width * height > MAX_INLINE_IMAGE_PIXELS:
        raise ZjwAssetLocalizationError("inline asset image dimensions are invalid")
    if not _has_complete_image_container(payload, media_type):
        raise ZjwAssetLocalizationError("inline asset image payload is truncated")

    try:
        pixmap = fitz.Pixmap(payload)
        decoded_width, decoded_height = pixmap.width, pixmap.height
    except Exception as exc:
        raise ZjwAssetLocalizationError("inline asset image decode failed") from exc
    if (
        decoded_width < 1
        or decoded_height < 1
        or decoded_width * decoded_height > MAX_INLINE_IMAGE_PIXELS
    ):
        raise ZjwAssetLocalizationError("inline asset decoded dimensions are invalid")


def _has_complete_image_container(payload: bytes, media_type: str) -> bool:
    if media_type == "image/png":
        return payload.endswith(b"\x00\x00\x00\x00IEND\xaeB\x60\x82")
    if media_type == "image/jpeg":
        return payload.endswith(b"\xff\xd9")
    if media_type == "image/gif":
        return payload.endswith(b";")
    if media_type == "image/webp":
        declared_size = int.from_bytes(payload[4:8], "little") + 8
        return len(payload) >= 12 and declared_size == len(payload)
    return False


def _image_dimensions(payload: bytes, media_type: str) -> tuple[int, int] | None:
    if media_type == "image/png":
        if (
            len(payload) < 33
            or payload[:8] != b"\x89PNG\r\n\x1a\n"
            or payload[8:16] != b"\x00\x00\x00\rIHDR"
        ):
            return None
        return int.from_bytes(payload[16:20], "big"), int.from_bytes(payload[20:24], "big")
    if media_type == "image/gif":
        if len(payload) < 10 or payload[:6] not in {b"GIF87a", b"GIF89a"}:
            return None
        return int.from_bytes(payload[6:8], "little"), int.from_bytes(payload[8:10], "little")
    if media_type == "image/jpeg":
        return _jpeg_dimensions(payload)
    if media_type == "image/webp":
        return _webp_dimensions(payload)
    return None


def _jpeg_dimensions(payload: bytes) -> tuple[int, int] | None:
    if len(payload) < 4 or payload[:2] != b"\xff\xd8":
        return None
    position = 2
    while position < len(payload):
        while position < len(payload) and payload[position] == 0xFF:
            position += 1
        if position >= len(payload):
            return None
        marker = payload[position]
        position += 1
        if marker in {0xD8, 0xD9, 0x01} or 0xD0 <= marker <= 0xD7:
            continue
        if position + 2 > len(payload):
            return None
        segment_length = int.from_bytes(payload[position : position + 2], "big")
        if segment_length < 2 or position + segment_length > len(payload):
            return None
        if marker in {
            0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
            0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
        }:
            if segment_length < 8:
                return None
            height = int.from_bytes(payload[position + 3 : position + 5], "big")
            width = int.from_bytes(payload[position + 5 : position + 7], "big")
            return width, height
        position += segment_length
    return None


def _webp_dimensions(payload: bytes) -> tuple[int, int] | None:
    if len(payload) < 30 or payload[:4] != b"RIFF" or payload[8:12] != b"WEBP":
        return None
    chunk = payload[12:16]
    if chunk == b"VP8X":
        return (
            int.from_bytes(payload[24:27], "little") + 1,
            int.from_bytes(payload[27:30], "little") + 1,
        )
    if chunk == b"VP8 " and payload[23:26] == b"\x9d\x01\x2a":
        return (
            int.from_bytes(payload[26:28], "little") & 0x3FFF,
            int.from_bytes(payload[28:30], "little") & 0x3FFF,
        )
    if chunk == b"VP8L" and payload[20] == 0x2F:
        bits = int.from_bytes(payload[21:25], "little")
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    return None


def _host_of(url: str) -> str:
    """Return the normalized host used to group assets by pinned connection."""

    return (urlsplit(url).hostname or "").lower().rstrip(".")


def _normalized_asset_url(raw_url: str, *, base_url: str | None) -> str:
    try:
        resolved = urljoin(base_url, raw_url) if base_url else raw_url
        parsed = urlsplit(resolved)
    except ValueError:
        return raw_url
    try:
        port = parsed.port
    except ValueError:
        return resolved
    host = (parsed.hostname or "").lower().rstrip(".")
    if not parsed.scheme or not host or parsed.username or parsed.password:
        return resolved
    netloc = host if port in {None, 443} else f"{host}:{port}"
    return urlunsplit((parsed.scheme.lower(), netloc, parsed.path or "/", parsed.query, ""))


def _mark_missing_img(img: Tag, *, reason: str) -> None:
    safe_reason = reason if reason in MISSING_ASSET_REASONS else "unsupported_url"
    img[MISSING_ASSET_ATTR] = "true"
    img[MISSING_ASSET_REASON_ATTR] = safe_reason
    img["alt"] = img.get("alt") or "missing image"
    img["title"] = "missing image"


def _missing_asset_data_uri(source_url: str) -> str:
    encoded = base64.b64encode(_missing_asset_svg(source_url)).decode("ascii")
    return f"data:image/svg+xml;base64,{encoded}"


def _redacted(url: str) -> str:
    if url.lower().startswith("data:"):
        return "embedded-data-uri"
    try:
        parsed = urlsplit(url)
    except ValueError:
        return f"invalid-url/{hashlib.sha256(url.encode('utf-8')).hexdigest()[:12]}"
    if parsed.scheme.lower() not in {"http", "https"}:
        return f"unsupported-url/{hashlib.sha256(url.encode('utf-8')).hexdigest()[:12]}"
    host = (parsed.hostname or "unknown-host").lower().rstrip(".")
    return f"{host}{parsed.path}"


def _collect_pending_asset_urls(
    images: Sequence[Tag],
    *,
    base_url: str | None,
) -> list[str]:
    """Collect the unique fetchable asset URLs for the default batch fetcher.

    判定条件必须与主循环保持一致：已由 sanitizer 标记缺图的、空 src 与 data: URI
    都不进入批量取回，其余按首次出现顺序唯一化。
    """

    pending: list[str] = []
    seen: set[str] = set()
    for img in images:
        if str(img.get(MISSING_ASSET_ATTR) or "").strip().lower() == "true":
            continue
        raw_src = str(img.get("src") or "").strip()
        if not raw_src or raw_src.lower().startswith("data:"):
            continue
        resolved = _normalized_asset_url(raw_src, base_url=base_url)
        if resolved in seen or not is_allowed_asset_url(resolved):
            continue
        seen.add(resolved)
        pending.append(resolved)
    if len(pending) > MAX_INLINE_UNIQUE_ASSETS:
        raise ZjwAssetLocalizationError("too many inline image URLs")
    return pending
