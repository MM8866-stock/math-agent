"""MinerU 远程解析服务客户端。

接口流程:
1. 通过 /api/v4/file-urls/batch 申请 batch_id 和上传地址。
2. 把本地文件 PUT 到预签名上传地址。
3. 轮询 /api/v4/extract-results/batch/{batch_id}，直到状态为 done。
4. 下载 full_zip_url 并解压 full.md、结构化 JSON、页图和图片资源。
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
    """MinerU 解析产物。

    字段说明:
    batch_id: MinerU 批次编号。
    full_md: MinerU 输出的完整 Markdown。
    content_list_v2: 结构化 OCR 块列表。
    model_json: MinerU 模型层面的原始结构。
    asset_dir: 解压后的产物目录。
    total_pages: 解析出的页数。
    """
    batch_id: str
    full_md: str = ""
    content_list_v2: list[list[dict[str, Any]]] = field(default_factory=list)
    model_json: list[list[dict[str, Any]]] = field(default_factory=list)
    asset_dir: Path | None = None  # 解压后的图片和页面资源目录。
    total_pages: int = 0


class MinerUClient:
    """MinerU 远程 API 的异步客户端。"""

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        model_version: str | None = None,
        poll_interval: int | None = None,
        poll_timeout: int | None = None,
    ):
        """初始化 MinerU 客户端。

        参数:
        base_url: MinerU 服务地址；为空时使用全局配置。
        token: MinerU 访问令牌；未传入时使用全局配置，显式空字符串应按无令牌处理。
        model_version: MinerU 解析模型版本。
        poll_interval: 轮询间隔秒数。
        poll_timeout: 单次解析轮询超时秒数。
        """
        self.base_url = (base_url or settings.MINERU_BASE_URL).rstrip("/")
        self.token = settings.MINERU_TOKEN if token is None else token
        self.model_version = model_version or settings.MINERU_MODEL_VERSION
        self.poll_interval = poll_interval or settings.MINERU_POLL_INTERVAL
        self.poll_timeout = poll_timeout or settings.MINERU_POLL_TIMEOUT
        self._consecutive_timeouts = 0

    def _headers(self, *, content_type: bool = True) -> dict[str, str]:
        """构造 MinerU 请求头。

        参数:
        content_type: 是否附带 JSON 内容类型。

        返回:
        包含授权令牌和可选内容类型的请求头。
        """
        h = {"Authorization": f"Bearer {self.token}"}
        if content_type:
            h["Content-Type"] = "application/json"
        return h

    async def submit_file(self, file_path: Path) -> str:
        """提交文件到 MinerU 并返回批次编号。

        参数:
        file_path: 本地待解析文件路径。

        返回:
        MinerU 返回的 batch_id。

        异常:
        BusinessError: 申请上传地址失败或上传到预签名地址失败。
        """
        # MinerU 远程 API 使用“先申请上传 URL，再 PUT 文件”的两段式流程。
        # 本地只保存 batch_id，后续轮询靠它查询解析状态。
        if os.environ.get("E2E_TEST"):
            logger.info("E2E_TEST: Mocking MinerU submit_file")
            return "e2e-mock-batch-id"

        if not self.token.strip():
            raise BusinessError(
                ErrorCode.OCR_SERVICE_UNAVAILABLE,
                "MinerU token is not configured",
            )

        file_name = file_path.name
        async with httpx.AsyncClient(timeout=60) as client:
            # 第一步：向 MinerU 申请预签名上传地址。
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

            # 第二步：把文件内容上传到预签名地址。
            upload_url = file_urls[0]
            file_bytes = file_path.read_bytes()
            put_resp = await client.put(
                upload_url,
                content=file_bytes,
                headers={},  # 预签名地址不需要额外 Content-Type。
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
        """轮询 MinerU 解析状态并下载解析产物。

        参数:
        batch_id: submit_file 返回的批次编号。
        output_dir: 解压 MinerU 产物的目标目录。
        max_retries: 短暂 HTTP 错误的最大重试次数。

        返回:
        包含 Markdown、结构化块和资源目录的解析结果。

        异常:
        BusinessError: 解析失败、轮询超时或服务不可用。
        """
        # 轮询只负责等 MinerU 完成；解析结果真正落地在 _download_and_extract。
        # 连续超时会触发简单熔断，避免后台任务进程长时间卡在不可用网络上。
        import asyncio
        import json

        if os.environ.get("E2E_TEST"):
            logger.info("E2E_TEST: Mocking MinerU poll_result")
            await asyncio.sleep(1)  # 模拟远程解析的短暂延迟。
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
                    self._consecutive_timeouts = 0  # 请求成功后重置连续超时计数。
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
        """下载 MinerU 结果压缩包并解压关键产物。

        参数:
        result_item: MinerU 轮询接口返回的单个结果项。
        output_dir: 解压目标目录。

        返回:
        填充了 full_md、content_list_v2、model_json 和资源目录的结果对象。
        """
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

        # 先写入临时 ZIP，再用标准库解压到目标目录。
        with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp:
            tmp.write(zip_content)
            tmp_path = Path(tmp.name)

        try:
            with zipfile.ZipFile(tmp_path) as zf:
                zf.extractall(output_dir)
        finally:
            tmp_path.unlink(missing_ok=True)

        result.asset_dir = output_dir

        # full.md 是切题阶段的兜底全文；content_list_v2 是归一化 OCR 块的主数据源。
        md_files = list(output_dir.rglob("full.md"))
        if md_files:
            result.full_md = md_files[0].read_text(encoding="utf-8")

        # MinerU 会用上传文档编号作为 JSON 文件名前缀，所以这里用通配符查找。
        cl_files = list(output_dir.rglob("*content_list_v2.json"))
        if cl_files:
            result.content_list_v2 = json.loads(
                cl_files[0].read_text(encoding="utf-8")
            )
            result.total_pages = len(result.content_list_v2)

        # model.json 保留模型原始结构，便于后续扩展或排查 OCR 问题。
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
        """下载 MinerU 结果 ZIP。

        参数:
        full_zip_url: MinerU 返回的结果压缩包地址。
        trust_env: 是否使用系统代理和环境网络配置。

        返回:
        ZIP 文件字节内容。

        异常:
        httpx.HTTPError: 下载失败或响应状态码错误。
        """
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
        """使用 DoH 解析结果域名后重试下载 ZIP。

        参数:
        full_zip_url: MinerU 返回的结果压缩包地址。
        host: 结果压缩包域名。
        original_exc: 触发兜底下载的原始 HTTP 异常。

        返回:
        ZIP 文件字节内容。

        异常:
        BusinessError: DoH 无法解析或兜底下载仍失败。
        """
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
        """用 curl 的域名解析覆盖能力兜底下载 ZIP。

        参数:
        full_zip_url: MinerU 返回的结果压缩包地址。
        host: 结果压缩包域名。
        ips: DoH 解析出的 IP 列表。

        返回:
        下载成功时返回 ZIP 字节；curl 不可用或全部失败时返回 None。
        """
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
        """通过阿里 DNS over HTTPS 查询域名 A 记录。

        参数:
        host: 待解析域名。

        返回:
        去重后的 IPv4 地址列表；解析失败时返回空列表。
        """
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
    """临时把指定域名解析到固定 IP 列表。

    参数:
    host: 需要覆盖解析的域名。
    ips: 临时使用的 A 记录 IP 列表。

    返回:
    上下文管理器，退出后恢复原始 DNS 解析函数。
    """
    original_getaddrinfo = socket.getaddrinfo

    def patched_getaddrinfo(request_host, port, family=0, type=0, proto=0, flags=0):
        """替换 socket.getaddrinfo 的局部解析函数。

        参数:
        request_host: 本次请求要解析的域名。
        port: 端口。
        family: 地址族。
        type: 套接字类型。
        proto: 协议编号。
        flags: 解析标志。

        返回:
        指定域名使用固定 IP 的解析结果，其他域名走原始解析。
        """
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
