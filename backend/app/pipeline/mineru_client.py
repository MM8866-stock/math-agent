"""与业务模型解耦的 MinerU 安全远程客户端。"""

from __future__ import annotations

import asyncio
import base64
import binascii
from dataclasses import dataclass, field
import json
from pathlib import Path, PurePosixPath
import socket
import shutil
import time
from collections.abc import AsyncIterator
from typing import Any, Callable
from urllib.parse import urlsplit
import uuid
import zipfile

import httpx

from app.config import settings
from app.services.imports.limits import MAX_PDF_BYTES, MIB
from app.services.safe_http import (
    PinnedAsyncHTTPTransport,
    PublicResolver,
    ResolvedHttpsTarget,
    SystemPublicResolver,
    resolve_public_https_target,
)
from app.utils.errors import BusinessError, ErrorCode


DEFAULT_MAX_RESPONSE_BYTES = 64 * 1024 * 1024
DEFAULT_MAX_ARCHIVE_FILES = 2000
DEFAULT_MAX_ARCHIVE_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
UPLOAD_CHUNK_BYTES = 1024 * 1024
DEFAULT_RETRY_BACKOFF_SECONDS = 1.0
_ALLOWED_ROOT_FILES = {"full.md"}
_ALLOWED_FLAT_FILES = {"layout.json"}
_ALLOWED_FLAT_SUFFIXES = ("_origin.pdf",)
_ALLOWED_JSON_SUFFIXES = ("content_list.json", "content_list_v2.json", "model.json")
_ALLOWED_ASSET_DIRS = {"images", "page_images", "pages"}
_TRANSIENT_DNS_ERRNOS = {
    value
    for name in ("EAI_AGAIN", "WSATRY_AGAIN")
    if isinstance(value := getattr(socket, name, None), int)
}


class MinerUError(BusinessError):
    """可安全上抛且不包含凭据或本地绝对路径的 MinerU 错误。"""

    def __init__(self, code: str, message: str, *, retryable: bool = False) -> None:
        self.retryable = retryable
        super().__init__(ErrorCode.OCR_SERVICE_UNAVAILABLE, message)
        self.code = code


@dataclass
class MinerUResult:
    """一次 MinerU 解析的产物：批次与请求 id、Markdown/content_list 路径、配图目录与总页数。"""
    batch_id: str
    request_id: str | None = None
    markdown_path: Path | None = None
    content_list_path: Path | None = None
    asset_dir: Path | None = None
    full_md: str = ""
    content_list_v2: list[Any] = field(default_factory=list)
    model_json: list[Any] = field(default_factory=list)
    raw_json_paths: tuple[Path, ...] = ()
    total_pages: int = 0


class MinerUClient:
    """只负责安全提交、轮询、下载和提取 MinerU 结果。"""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        model_version: str | None = None,
        poll_interval: float | None = None,
        poll_timeout: float | None = None,
        *,
        max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
        max_archive_files: int = DEFAULT_MAX_ARCHIVE_FILES,
        max_archive_uncompressed_bytes: int = DEFAULT_MAX_ARCHIVE_UNCOMPRESSED_BYTES,
        retry_backoff_seconds: float = DEFAULT_RETRY_BACKOFF_SECONDS,
        request_attempts: int = 3,
        resolver: PublicResolver | None = None,
        transport_factory: Callable[[ResolvedHttpsTarget], httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        self.base_url = (settings.MINERU_BASE_URL if base_url is None else base_url).rstrip("/")
        self.token = settings.MINERU_TOKEN if token is None else token
        self.model_version = settings.MINERU_MODEL_VERSION if model_version is None else model_version
        self.poll_interval = settings.MINERU_POLL_INTERVAL if poll_interval is None else poll_interval
        self.poll_timeout = settings.MINERU_POLL_TIMEOUT if poll_timeout is None else poll_timeout
        self.max_response_bytes = max_response_bytes
        self.max_archive_files = max_archive_files
        self.max_archive_uncompressed_bytes = max_archive_uncompressed_bytes
        self.retry_backoff_seconds = retry_backoff_seconds
        if type(request_attempts) is not int or not 1 <= request_attempts <= 3:
            raise ValueError("request_attempts must be between 1 and 3")
        self.request_attempts = request_attempts
        self._resolver = resolver or SystemPublicResolver()
        self._transport_factory = transport_factory or PinnedAsyncHTTPTransport

    def _require_configured(self) -> None:
        if not isinstance(self.token, str) or not self.token.strip():
            raise MinerUError("MINERU_NOT_CONFIGURED", "MinerU token is not configured", retryable=False)
        if self._is_expired_jwt_token(self.token):
            raise MinerUError(
                "MINERU_TOKEN_EXPIRED",
                "MinerU token has expired",
                retryable=False,
            )
        self._validate_url_syntax(self.base_url, require_base_host=True)

    @staticmethod
    def _is_expired_jwt_token(token: str) -> bool:
        """仅将可解析 JWT 的已过期声明作为本地预检，不记录或暴露令牌内容。"""

        segments = token.strip().split(".")
        if len(segments) != 3:
            return False
        try:
            payload_segment = segments[1].encode("ascii")
            padded_payload = payload_segment + b"=" * (-len(payload_segment) % 4)
            payload = json.loads(base64.urlsafe_b64decode(padded_payload))
        except (UnicodeEncodeError, binascii.Error, ValueError, json.JSONDecodeError):
            return False
        if not isinstance(payload, dict):
            return False
        expires_at = payload.get("exp")
        return (
            isinstance(expires_at, (int, float))
            and not isinstance(expires_at, bool)
            and expires_at <= time.time()
        )

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token.strip()}"}

    async def _sleep_before_retry(self, attempt: int) -> None:
        # 429/5xx 多为限流或服务端抖动，毫秒级间隔等于立即重发；
        # 秒级指数退避才能给远端留出恢复窗口。
        await asyncio.sleep(self.retry_backoff_seconds * (2 ** attempt))

    async def submit_file(
        self,
        file_path: Path,
        *,
        content_factory: Callable[[], AsyncIterator[bytes]] | None = None,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> str:
        """申请上传地址并把标准 PDF 上传到 MinerU，返回 batch_id。"""
        self._require_configured()
        if cancel_requested and cancel_requested():
            raise MinerUError("MINERU_CANCELLED", "MinerU 阶段已取消")
        if not file_path.is_file():
            raise MinerUError("MINERU_INPUT_INVALID", "标准 PDF 不可读取", retryable=False)
        if file_path.stat().st_size > MAX_PDF_BYTES:
            raise MinerUError(
                "MINERU_INPUT_TOO_LARGE",
                f"PDF 超过导入链路统一上限 {MAX_PDF_BYTES / MIB:g} MiB，未提交 MinerU",
                retryable=False,
            )
        response = await self._request_with_retry(
            None,
            "POST",
            f"{self.base_url}/api/v4/file-urls/batch",
            headers={**self._headers(), "Content-Type": "application/json"},
            json={
                "files": [{"name": file_path.name, "is_ocr": True}],
                "model_version": self.model_version,
            },
            cancel_requested=cancel_requested,
        )
        body = self._json_response(response)
        data = body.get("data") if body.get("code") == 0 else None
        batch_id = str((data or {}).get("batch_id") or "").strip()
        urls = (data or {}).get("file_urls") or []
        if not batch_id or not urls:
            raise MinerUError("MINERU_SUBMIT_FAILED", "MinerU 提交响应不完整")
        upload_url = str(urls[0])
        self._validate_url_syntax(upload_url)
        if cancel_requested and cancel_requested():
            raise MinerUError("MINERU_CANCELLED", "MinerU 阶段已取消")
        upload = await self._request_with_retry(
            None,
            "PUT",
            upload_url,
            content_factory=content_factory or (lambda: self._file_chunks(file_path)),
            cancel_requested=cancel_requested,
        )
        if upload.status_code not in {200, 201, 204}:
            raise MinerUError("MINERU_UPLOAD_FAILED", "MinerU 文件上传失败")
        return batch_id

    async def poll_result(
        self,
        batch_id: str,
        output_dir: Path,
        *,
        cancel_requested: Callable[[], bool] | None = None,
    ) -> MinerUResult:
        """轮询批次结果直到完成：下载归档并解包，返回解析产物。"""
        self._require_configured()
        deadline = time.monotonic() + float(self.poll_timeout)
        url = f"{self.base_url}/api/v4/extract-results/batch/{batch_id}"
        while time.monotonic() < deadline:
            if cancel_requested and cancel_requested():
                raise MinerUError("MINERU_CANCELLED", "MinerU 阶段已取消")
            response = await self._request_with_retry(
                None, "GET", url, headers=self._headers(), cancel_requested=cancel_requested
            )
            body = self._json_response(response)
            items = (body.get("data") or {}).get("extract_result") or []
            item = items[0] if items else {}
            state = item.get("state")
            if state == "done":
                archive_url = str(item.get("full_zip_url") or "")
                if not archive_url:
                    raise MinerUError("MINERU_OUTPUT_INCOMPLETE", "MinerU 结果缺少归档")
                self._validate_url_syntax(archive_url)
                archive_path = await self._download_bounded(
                    None, archive_url, cancel_requested, output_dir.parent
                )
                return self.extract_archive_file(
                    archive_path,
                    output_dir,
                    batch_id=batch_id,
                    request_id=str(item.get("request_id") or "") or None,
                )
            if state == "failed":
                raise MinerUError(
                    "MINERU_REMOTE_FAILED", "MinerU 解析失败", retryable=False
                )
            await asyncio.sleep(
                min(float(self.poll_interval), max(0.0, deadline - time.monotonic()))
            )
        raise MinerUError("MINERU_POLL_TIMEOUT", "MinerU 轮询超过总时限")

    async def _download_bounded(
        self,
        client: httpx.AsyncClient,
        url: str,
        cancel_requested: Callable[[], bool] | None,
        destination_dir: Path,
    ) -> Path:
        self._validate_url_syntax(url)
        destination_dir.mkdir(parents=True, exist_ok=True)
        destination = destination_dir / f".{uuid.uuid4()}.mineru.zip"
        try:
            for attempt in range(self.request_attempts):
                if cancel_requested and cancel_requested():
                    raise MinerUError("MINERU_CANCELLED", "MinerU 阶段已取消")
                try:
                    async with await self._safe_client(url) as safe_client:
                        async with safe_client.stream("GET", url) as response:
                            if response.status_code in {408, 425, 429} or response.status_code >= 500:
                                if attempt < self.request_attempts - 1:
                                    await self._sleep_before_retry(attempt)
                                    continue
                                raise MinerUError(
                                    "MINERU_HTTP_TEMPORARY",
                                    "MinerU 临时 HTTP 错误",
                                    retryable=True,
                                )
                            if 400 <= response.status_code < 500:
                                raise MinerUError(
                                    "MINERU_HTTP_REJECTED",
                                    "MinerU 拒绝请求",
                                    retryable=False,
                                )
                            declared = int(response.headers.get("content-length") or 0)
                            if declared > self.max_response_bytes:
                                raise MinerUError(
                                    "MINERU_RESPONSE_TOO_LARGE", "MinerU 响应超过大小限制"
                                )
                            total = 0
                            with destination.open("xb") as archive_file:
                                async for chunk in response.aiter_bytes():
                                    if cancel_requested and cancel_requested():
                                        raise MinerUError(
                                            "MINERU_CANCELLED", "MinerU 阶段已取消"
                                        )
                                    total += len(chunk)
                                    if total > self.max_response_bytes:
                                        raise MinerUError(
                                            "MINERU_RESPONSE_TOO_LARGE",
                                            "MinerU 响应超过大小限制",
                                        )
                                    archive_file.write(chunk)
                            return destination
                except (httpx.TimeoutException, httpx.NetworkError) as exc:
                    destination.unlink(missing_ok=True)
                    if attempt == self.request_attempts - 1:
                        raise MinerUError(
                            "MINERU_HTTP_TEMPORARY",
                            "MinerU 临时网络错误",
                            retryable=True,
                        ) from exc
                    await self._sleep_before_retry(attempt)
            raise AssertionError("unreachable")
        except Exception:
            destination.unlink(missing_ok=True)
            raise

    async def _request_with_retry(self, client, method: str, url: str, **kwargs):
        cancel_requested = kwargs.pop("cancel_requested", None)
        content_factory = kwargs.pop("content_factory", None)
        require_base_host = url.startswith(self.base_url)
        self._validate_url_syntax(url, require_base_host=require_base_host)
        for attempt in range(self.request_attempts):
            if cancel_requested and cancel_requested():
                raise MinerUError("MINERU_CANCELLED", "MinerU 阶段已取消")
            try:
                attempt_kwargs = dict(kwargs)
                if content_factory is not None:
                    attempt_kwargs["content"] = content_factory()
                async with await self._safe_client(
                    url, require_base_host=require_base_host
                ) as safe_client:
                    response = await safe_client.request(method, url, **attempt_kwargs)
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                if attempt == self.request_attempts - 1:
                    raise MinerUError(
                        "MINERU_HTTP_TEMPORARY",
                        "MinerU 临时网络错误",
                        retryable=True,
                    ) from exc
                await self._sleep_before_retry(attempt)
                continue
            if response.status_code in {408, 425, 429} or 500 <= response.status_code < 600:
                if attempt == self.request_attempts - 1:
                    raise MinerUError(
                        "MINERU_HTTP_TEMPORARY",
                        "MinerU 临时 HTTP 错误",
                        retryable=True,
                    )
                await self._sleep_before_retry(attempt)
                continue
            if 400 <= response.status_code < 500:
                raise MinerUError("MINERU_HTTP_REJECTED", "MinerU 拒绝请求", retryable=False)
            response.raise_for_status()
            return response
        raise AssertionError("unreachable")

    async def _safe_client(
        self, url: str, *, require_base_host: bool = False
    ) -> httpx.AsyncClient:
        try:
            target = await resolve_public_https_target(
                url,
                resolver=self._resolver,
                approved_hosts={urlsplit(self.base_url).hostname}
                if require_base_host
                else None,
            )
        except socket.gaierror as exc:
            retryable = exc.errno in _TRANSIENT_DNS_ERRNOS
            raise MinerUError(
                "MINERU_DNS_FAILED", "MinerU 域名解析失败", retryable=retryable
            ) from exc
        except ValueError as exc:
            raise MinerUError(
                "MINERU_URL_UNSAFE", "MinerU URL 不安全", retryable=False
            ) from exc
        return httpx.AsyncClient(
            transport=self._transport_factory(target),
            timeout=httpx.Timeout(30.0, connect=10.0),
            follow_redirects=False,
            trust_env=False,
        )

    async def _file_chunks(self, file_path: Path):
        with file_path.open("rb") as source:
            while chunk := source.read(UPLOAD_CHUNK_BYTES):
                yield chunk

    def _json_response(self, response: httpx.Response) -> dict[str, Any]:
        if len(response.content) > min(self.max_response_bytes, 4 * 1024 * 1024):
            raise MinerUError("MINERU_RESPONSE_TOO_LARGE", "MinerU JSON 响应超过大小限制")
        try:
            body = response.json()
        except ValueError as exc:
            raise MinerUError("MINERU_RESPONSE_INVALID", "MinerU 响应不是有效 JSON") from exc
        if not isinstance(body, dict):
            raise MinerUError("MINERU_RESPONSE_INVALID", "MinerU 响应结构无效")
        return body

    def extract_archive(
        self,
        archive: bytes,
        output_dir: Path,
        *,
        batch_id: str,
        request_id: str | None = None,
    ) -> MinerUResult:
        """把内存中的归档字节落成临时 zip 后复用文件解包流程。"""
        archive_path = output_dir.parent / f".{output_dir.name}.zip"
        archive_path.write_bytes(archive)
        return self.extract_archive_file(
            archive_path,
            output_dir,
            batch_id=batch_id,
            request_id=request_id,
        )

    def extract_archive_file(
        self,
        archive_path: Path,
        output_dir: Path,
        *,
        batch_id: str,
        request_id: str | None = None,
    ) -> MinerUResult:
        """安全解包归档到 output_dir：限制文件数与解压总大小，拒绝绝对路径与 .. 成员。"""
        output_dir.mkdir(parents=True, exist_ok=False)
        try:
            with zipfile.ZipFile(archive_path) as zipped:
                infos = zipped.infolist()
                if len(infos) > self.max_archive_files:
                    raise MinerUError("MINERU_ARCHIVE_TOO_LARGE", "MinerU 归档文件数过多")
                total = sum(info.file_size for info in infos)
                if total > self.max_archive_uncompressed_bytes:
                    raise MinerUError("MINERU_ARCHIVE_TOO_LARGE", "MinerU 归档解压大小过大")
                for info in infos:
                    relative = PurePosixPath(info.filename)
                    if relative.is_absolute() or ".." in relative.parts or not self._allowed_member(
                        relative, is_dir=info.is_dir()
                    ):
                        raise MinerUError("MINERU_ARCHIVE_UNSAFE", "MinerU 归档包含非法路径")
                    target = output_dir.joinpath(*relative.parts)
                    if info.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zipped.open(info) as source, target.open("xb") as destination:
                        remaining = info.file_size
                        while remaining:
                            chunk = source.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise MinerUError("MINERU_ARCHIVE_TRUNCATED", "MinerU 归档被截断")
                            destination.write(chunk)
                            remaining -= len(chunk)
                markdown = next(output_dir.rglob("full.md"), None)
                content = next(
                    (path for path in output_dir.rglob("*.json") if path.name.endswith(("content_list.json", "content_list_v2.json"))),
                    None,
                )
                result = MinerUResult(
                    batch_id=batch_id,
                    request_id=request_id,
                    markdown_path=markdown,
                    content_list_path=content,
                    asset_dir=output_dir,
                )
                if markdown:
                    result.full_md = markdown.read_text(encoding="utf-8")
                if content:
                    result.content_list_v2 = json.loads(content.read_text(encoding="utf-8"))
                    result.total_pages = len(result.content_list_v2)
                raw_json_paths = tuple(
                    sorted(
                        path
                        for path in output_dir.rglob("*.json")
                        if path != content
                    )
                )
                result.raw_json_paths = raw_json_paths
                model = next(
                    (path for path in raw_json_paths if path.name.endswith("model.json")),
                    None,
                )
                if model is None:
                    raise MinerUError(
                        "MINERU_OUTPUT_INCOMPLETE", "MinerU 结果缺少 model.json"
                    )
                result.model_json = json.loads(model.read_text(encoding="utf-8"))
                return result
        except (zipfile.BadZipFile, UnicodeDecodeError, json.JSONDecodeError) as exc:
            shutil.rmtree(output_dir, ignore_errors=True)
            raise MinerUError("MINERU_ARCHIVE_INVALID", "MinerU 归档损坏") from exc
        except MinerUError:
            shutil.rmtree(output_dir, ignore_errors=True)
            raise
        finally:
            archive_path.unlink(missing_ok=True)

    def _allowed_member(self, path: PurePosixPath, *, is_dir: bool = False) -> bool:
        if not path.parts:
            return False
        if path.name in _ALLOWED_FLAT_FILES or path.name.endswith(
            _ALLOWED_FLAT_SUFFIXES
        ):
            return len(path.parts) == 1 and not is_dir
        if path.name in _ALLOWED_ROOT_FILES or path.name.endswith(_ALLOWED_JSON_SUFFIXES):
            return True
        return any(part in _ALLOWED_ASSET_DIRS for part in path.parts[:-1])

    def _validate_url_syntax(self, url: str, *, require_base_host: bool = False) -> None:
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise MinerUError("MINERU_URL_UNSAFE", "MinerU URL 不安全", retryable=False)
        base_host = urlsplit(self.base_url).hostname
        if require_base_host and parsed.hostname != base_host:
            raise MinerUError("MINERU_URL_UNSAFE", "MinerU API 主机不匹配", retryable=False)
