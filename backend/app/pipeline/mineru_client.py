"""MinerU remote API client — submit files and poll for parse results.

API flow:
  1. POST /api/v4/file-urls/batch  →  batch_id + upload URL
  2. PUT file to upload URL
  3. Poll GET /api/v4/extract-results/batch/{batch_id}  until state == 'done'
  4. Download full_zip_url, extract assets
"""

import logging
import os
import shutil
import socket
import subprocess
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)


@dataclass
class MinerUResult:
    """Parsed output from MinerU."""
    batch_id: str
    full_md: str = ""
    content_list_v2: list[list[dict[str, Any]]] = field(default_factory=list)
    model_json: list[list[dict[str, Any]]] = field(default_factory=list)
    asset_dir: Path | None = None  # extracted images/ directory
    total_pages: int = 0


class MinerUClient:
    """Async HTTP client for MinerU remote API."""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        model_version: str | None = None,
        poll_interval: int | None = None,
        poll_timeout: int | None = None,
    ):
        self.base_url = (base_url or settings.MINERU_BASE_URL).rstrip("/")
        self.token = token or settings.MINERU_TOKEN
        self.model_version = model_version or settings.MINERU_MODEL_VERSION
        self.poll_interval = poll_interval or settings.MINERU_POLL_INTERVAL
        self.poll_timeout = poll_timeout or settings.MINERU_POLL_TIMEOUT
        self._consecutive_timeouts = 0

    def _headers(self, *, content_type: bool = True) -> dict[str, str]:
        h = {"Authorization": f"Bearer {self.token}"}
        if content_type:
            h["Content-Type"] = "application/json"
        return h

    async def submit_file(self, file_path: Path) -> str:
        """Submit a file to MinerU and return batch_id.

        Steps:
          1. Get presigned upload URL via /api/v4/file-urls/batch
          2. PUT the file to the upload URL
        """
        # MinerU 远程 API 使用“先申请上传 URL，再 PUT 文件”的两段式流程。
        # 本地只保存 batch_id，后续轮询靠它查询解析状态。
        if os.environ.get("E2E_TEST"):
            logger.info("E2E_TEST: Mocking MinerU submit_file")
            return "e2e-mock-batch-id"
            
        file_name = file_path.name
        async with httpx.AsyncClient(timeout=60) as client:
            # Step 1: get upload URL
            resp = await client.post(
                f"{self.base_url}/api/v4/file-urls/batch",
                headers=self._headers(),
                json={
                    "files": [{"name": file_name, "is_ocr": True}],
                    "model_version": self.model_version,
                },
            )
            resp.raise_for_status()
            body = resp.json()
            if body.get("code") != 0:
                raise BusinessError(
                    ErrorCode.OCR_SERVICE_UNAVAILABLE,
                    f"MinerU submit failed: {body.get('msg', 'unknown')}",
                )

            batch_id: str = body["data"]["batch_id"]
            file_urls: list[str] = body["data"]["file_urls"]
            if not file_urls:
                raise BusinessError(
                    ErrorCode.OCR_SERVICE_UNAVAILABLE,
                    "MinerU returned no upload URLs",
                )

            # Step 2: PUT file to presigned URL
            upload_url = file_urls[0]
            file_bytes = file_path.read_bytes()
            put_resp = await client.put(
                upload_url,
                content=file_bytes,
                headers={},  # no Content-Type for presigned URL
            )
            if put_resp.status_code != 200:
                raise BusinessError(
                    ErrorCode.OCR_SERVICE_UNAVAILABLE,
                    f"File upload to MinerU failed: HTTP {put_resp.status_code}",
                )

        logger.info("MinerU: submitted %s → batch_id=%s", file_name, batch_id)
        return batch_id

    async def poll_result(
        self,
        batch_id: str,
        output_dir: Path,
        max_retries: int = 2,
    ) -> MinerUResult:
        """Poll MinerU until parsing is done, then download and extract results.

        Args:
            batch_id: The batch ID from submit_file.
            output_dir: Directory to extract assets into.
            max_retries: Max retries on transient errors.
        """
        # 轮询只负责等 MinerU 完成；解析结果真正落地在 _download_and_extract。
        # 连续超时会触发简单熔断，避免 worker 长时间卡在不可用网络上。
        import asyncio
        import json

        if os.environ.get("E2E_TEST"):
            logger.info("E2E_TEST: Mocking MinerU poll_result")
            await asyncio.sleep(1) # Simulating slight delay
            output_dir.mkdir(parents=True, exist_ok=True)
            
            result = MinerUResult(batch_id=batch_id, asset_dir=output_dir, total_pages=1)
            fixture_dir = Path(__file__).parent.parent.parent / "tests" / "fixtures" / "e2e_mock"
            
            if (fixture_dir / "full.md").exists():
                result.full_md = (fixture_dir / "full.md").read_text(encoding="utf-8")
            if (fixture_dir / "content_list_v2.json").exists():
                result.content_list_v2 = json.loads((fixture_dir / "content_list_v2.json").read_text(encoding="utf-8"))
            
            return result

        url = f"{self.base_url}/api/v4/extract-results/batch/{batch_id}"
        poll_headers = self._headers(content_type=False)
        max_polls = self.poll_timeout // self.poll_interval
        retries = 0

        async with httpx.AsyncClient(timeout=30) as client:
            for attempt in range(max_polls):
                try:
                    resp = await client.get(url, headers=poll_headers)
                    resp.raise_for_status()
                    body = resp.json()
                    self._consecutive_timeouts = 0  # reset on success
                except httpx.TimeoutException:
                    self._consecutive_timeouts += 1
                    if self._consecutive_timeouts >= 3:
                        raise BusinessError(
                            ErrorCode.PARSE_TIMEOUT,
                            "MinerU: 3 consecutive poll timeouts, circuit breaker tripped",
                        )
                    logger.warning("MinerU poll timeout (%d/3)", self._consecutive_timeouts)
                    await asyncio.sleep(self.poll_interval)
                    continue
                except httpx.HTTPStatusError as exc:
                    retries += 1
                    if retries > max_retries:
                        raise BusinessError(
                            ErrorCode.OCR_SERVICE_UNAVAILABLE,
                            f"MinerU poll HTTP error: {exc.response.status_code}",
                        )
                    await asyncio.sleep(self.poll_interval)
                    continue

                if body.get("code") != 0:
                    logger.warning("MinerU poll error: %s", body.get("msg"))
                    await asyncio.sleep(self.poll_interval)
                    continue

                extract_results = body.get("data", {}).get("extract_result", [])
                if not extract_results:
                    await asyncio.sleep(self.poll_interval)
                    continue

                item = extract_results[0]
                state = item.get("state", "unknown")
                logger.info("MinerU poll [%d]: state=%s", attempt + 1, state)

                if state == "done":
                    # done 后下载完整 zip，里面包含 full.md、content_list_v2、页图和图片资源。
                    return await self._download_and_extract(item, output_dir)

                if state == "failed":
                    raise BusinessError(
                        ErrorCode.OCR_SERVICE_UNAVAILABLE,
                        f"MinerU parse failed: {item.get('err_msg', 'unknown')}",
                    )

                await asyncio.sleep(self.poll_interval)

        raise BusinessError(
            ErrorCode.PARSE_TIMEOUT,
            f"MinerU poll timeout after {max_polls} attempts",
        )

    async def _download_and_extract(
        self,
        result_item: dict[str, Any],
        output_dir: Path,
    ) -> MinerUResult:
        """Download full_zip_url and extract contents."""
        import json

        full_zip_url = result_item.get("full_zip_url", "")
        output_dir.mkdir(parents=True, exist_ok=True)

        result = MinerUResult(batch_id=result_item.get("batch_id", ""))

        if not full_zip_url:
            logger.warning("MinerU: no full_zip_url in result")
            return result

        zip_host = urlparse(full_zip_url).netloc or "unknown-host"
        logger.info("MinerU: downloading result zip from %s", zip_host)
        try:
            # 先尊重系统代理/环境变量；失败后再直连，兼容本机和远程部署网络差异。
            zip_content = await self._download_result_zip(full_zip_url, trust_env=True)
        except (httpx.ConnectError, httpx.ProxyError, httpx.TimeoutException) as first_exc:
            logger.warning(
                "MinerU result download failed via environment network settings "
                "(host=%s, error=%s); retrying with trust_env=False",
                zip_host,
                type(first_exc).__name__,
            )
            try:
                zip_content = await self._download_result_zip(full_zip_url, trust_env=False)
            except httpx.HTTPError as exc:
                zip_content = await self._download_result_zip_with_doh(full_zip_url, zip_host, exc)
        except httpx.HTTPError as exc:
            raise BusinessError(
                ErrorCode.OCR_SERVICE_UNAVAILABLE,
                f"MinerU result download failed from {zip_host}: {type(exc).__name__}",
            ) from exc

        # Write zip to temp file and extract
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp.write(zip_content)
            tmp_path = Path(tmp.name)

        try:
            with zipfile.ZipFile(tmp_path) as zf:
                zf.extractall(output_dir)
        finally:
            tmp_path.unlink(missing_ok=True)

        # Parse key files
        result.asset_dir = output_dir

        # full.md
        # full.md 是切题阶段的兜底全文；content_list_v2 是归一化 OCR 块的主数据源。
        md_files = list(output_dir.rglob("full.md"))
        if md_files:
            result.full_md = md_files[0].read_text(encoding="utf-8")

        # MinerU prefixes output JSON names with the uploaded document id, e.g.
        # ``<uuid>_content_list_v2.json``.
        cl_files = list(output_dir.rglob("*content_list_v2.json"))
        if cl_files:
            result.content_list_v2 = json.loads(
                cl_files[0].read_text(encoding="utf-8")
            )
            result.total_pages = len(result.content_list_v2)

        # model.json
        mj_files = list(output_dir.rglob("*model.json"))
        if mj_files:
            result.model_json = json.loads(
                mj_files[0].read_text(encoding="utf-8")
            )

        logger.info(
            "MinerU: extracted %d pages, %d assets",
            result.total_pages,
            len(list((output_dir / "images").glob("*"))) if (output_dir / "images").exists() else 0,
        )
        return result

    async def _download_result_zip(self, full_zip_url: str, *, trust_env: bool) -> bytes:
        async with httpx.AsyncClient(timeout=120, trust_env=trust_env) as client:
            response = await client.get(full_zip_url)
            response.raise_for_status()
            return response.content

    async def _download_result_zip_with_doh(
        self,
        full_zip_url: str,
        host: str,
        original_exc: httpx.HTTPError,
    ) -> bytes:
        # 某些网络环境 DNS 解析不稳定时，用 DoH 解析 A 记录后强制指定 IP 重试下载。
        ips = await self._resolve_a_records_via_doh(host)
        if not ips:
            raise BusinessError(
                ErrorCode.OCR_SERVICE_UNAVAILABLE,
                f"MinerU result download failed from {host}: {type(original_exc).__name__}",
            ) from original_exc

        logger.warning("MinerU: retrying result zip download with DoH-resolved IPs for %s: %s", host, ips)
        try:
            with _force_dns_resolution(host, ips):
                return await self._download_result_zip(full_zip_url, trust_env=False)
        except httpx.HTTPError as exc:
            curl_content = self._download_result_zip_with_curl(full_zip_url, host, ips)
            if curl_content is not None:
                return curl_content
            raise BusinessError(
                ErrorCode.OCR_SERVICE_UNAVAILABLE,
                f"MinerU result download failed from {host}: {type(exc).__name__}",
            ) from exc

    def _download_result_zip_with_curl(
        self,
        full_zip_url: str,
        host: str,
        ips: list[str],
    ) -> bytes | None:
        # curl --resolve 是最后兜底：保持 HTTPS SNI，同时绕过本进程 DNS 问题。
        curl = shutil.which("curl.exe") or shutil.which("curl")
        if not curl:
            logger.warning("MinerU: curl fallback unavailable")
            return None

        for ip in ips:
            with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
                tmp_path = Path(tmp.name)
            try:
                command = [
                    curl,
                    "--fail",
                    "--location",
                    "--silent",
                    "--show-error",
                    "--max-time",
                    "120",
                    "--resolve",
                    f"{host}:443:{ip}",
                    "--output",
                    str(tmp_path),
                    full_zip_url,
                ]
                logger.warning("MinerU: retrying result zip download with curl --resolve %s:443:%s", host, ip)
                completed = subprocess.run(
                    command,
                    capture_output=True,
                    text=True,
                    timeout=130,
                    check=False,
                )
                if completed.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
                    return tmp_path.read_bytes()
                logger.warning(
                    "MinerU: curl fallback failed for %s (%s): %s",
                    ip,
                    completed.returncode,
                    (completed.stderr or completed.stdout).strip(),
                )
            except Exception as exc:
                logger.warning("MinerU: curl fallback errored for %s: %s", ip, type(exc).__name__)
            finally:
                tmp_path.unlink(missing_ok=True)
        return None

    async def _resolve_a_records_via_doh(self, host: str) -> list[str]:
        try:
            async with httpx.AsyncClient(timeout=10, trust_env=True) as client:
                response = await client.get(
                    "https://dns.alidns.com/resolve",
                    params={"name": host, "type": "A"},
                )
                response.raise_for_status()
                body = response.json()
        except Exception as exc:
            logger.warning("MinerU: DoH resolve failed for %s: %s", host, type(exc).__name__)
            return []

        ips: list[str] = []
        for item in body.get("Answer", []) or []:
            if item.get("type") == 1:
                ip = item.get("data")
                if isinstance(ip, str) and ip not in ips:
                    ips.append(ip)
        return ips


@contextmanager
def _force_dns_resolution(host: str, ips: list[str]):
    """Temporarily resolve one host to explicit A records while preserving SNI."""
    original_getaddrinfo = socket.getaddrinfo

    def patched_getaddrinfo(request_host, port, family=0, type=0, proto=0, flags=0):
        if request_host == host:
            results = []
            for ip in ips:
                results.extend(original_getaddrinfo(ip, port, family, type, proto, flags))
            return results
        return original_getaddrinfo(request_host, port, family, type, proto, flags)

    socket.getaddrinfo = patched_getaddrinfo
    try:
        yield
    finally:
        socket.getaddrinfo = original_getaddrinfo
