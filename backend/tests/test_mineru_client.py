"""MinerU 安全客户端测试。"""

import io
import os
import base64
from pathlib import Path
import sys
import zipfile

import pytest
import httpx

from app.config import settings
from app.pipeline.mineru_client import MinerUClient, MinerUError


class SequencedResolver:
    """按调用顺序返回预置解析结果的假 DNS 解析器，并记录调用次数。"""
    def __init__(self, batches):
        self.batches = list(batches)
        self.calls = 0

    async def resolve(self, hostname, port):
        """按序返回一批解析结果并累加调用次数。"""
        result = self.batches[self.calls]
        self.calls += 1
        return tuple(result)


@pytest.mark.asyncio
async def test_mineru_submit_rejects_empty_token_before_http(tmp_path, monkeypatch):
    """确认空 token 在发起 HTTP 前即被拒绝为 MINERU_NOT_CONFIGURED。"""
    monkeypatch.delenv("E2E_TEST", raising=False)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    client = MinerUClient(token="")

    with pytest.raises(MinerUError) as exc_info:
        await client.submit_file(pdf_path)

    assert exc_info.value.code == "MINERU_NOT_CONFIGURED"
    assert "MinerU token is not configured" in exc_info.value.message


@pytest.mark.asyncio
async def test_explicit_whitespace_token_never_falls_back_or_calls_http(
    tmp_path, monkeypatch
):
    """确认显式空白 token 不回退到配置值，也不创建 HTTP 客户端。"""
    monkeypatch.setattr(settings, "MINERU_TOKEN", "real-secret")
    called = False

    class ForbiddenClient:
        def __init__(self, **kwargs):
            nonlocal called
            called = True

    monkeypatch.setattr("app.pipeline.mineru_client.httpx.AsyncClient", ForbiddenClient)
    client = MinerUClient(token="   ")

    with pytest.raises(MinerUError) as raised:
        await client.submit_file(tmp_path / "paper.pdf")

    assert raised.value.code == "MINERU_NOT_CONFIGURED"
    assert called is False


@pytest.mark.asyncio
async def test_expired_jwt_token_rejected_before_http(tmp_path, monkeypatch):
    """确认过期 JWT token 在发起 HTTP 前被拒为不可重试的 MINERU_TOKEN_EXPIRED。"""
    payload = base64.urlsafe_b64encode(b'{"exp": 0}').decode().rstrip("=")
    token = f"header.{payload}.signature"
    called = False

    class ForbiddenClient:
        def __init__(self, **kwargs):
            nonlocal called
            called = True

    monkeypatch.setattr("app.pipeline.mineru_client.httpx.AsyncClient", ForbiddenClient)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")

    with pytest.raises(MinerUError) as raised:
        await MinerUClient(token=token).submit_file(pdf_path)

    assert raised.value.code == "MINERU_TOKEN_EXPIRED"
    assert raised.value.retryable is False
    assert called is False


def test_extract_archive_rejects_zip_slip(tmp_path):
    """确认解包拒绝 Zip Slip 路径且不写出越界文件。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("../escape.md", "secret")

    client = MinerUClient(token="token")
    with pytest.raises(MinerUError) as raised:
        client.extract_archive(archive.getvalue(), tmp_path / "out", batch_id="batch")

    assert raised.value.code == "MINERU_ARCHIVE_UNSAFE"
    assert raised.value.retryable is False
    assert not (tmp_path / "escape.md").exists()


def test_extract_archive_rejects_compression_bomb(tmp_path):
    """确认解包超过未压缩体积上限时报 MINERU_ARCHIVE_TOO_LARGE 且不可重试。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("full.md", "A" * 4096)

    client = MinerUClient(token="token", max_archive_uncompressed_bytes=128)
    with pytest.raises(MinerUError) as raised:
        client.extract_archive(archive.getvalue(), tmp_path / "out", batch_id="batch")

    assert raised.value.code == "MINERU_ARCHIVE_TOO_LARGE"
    assert raised.value.retryable is False


def test_extract_archive_accepts_observed_root_level_mineru_outputs(tmp_path):
    """确认接受实测的根级 MinerU 产物，并解析 model.json 与保留原始 PDF。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("paper_content_list_v2.json", "[]")
        zipped.writestr("paper_content_list.json", "[]")
        zipped.writestr("paper_model.json", '[{"layout": "question"}]')
        zipped.writestr("paper_origin.pdf", b"%PDF-1.7\n%%EOF\n")
        zipped.writestr("full.md", "# 试卷")
        zipped.writestr("layout.json", '{"pages": []}')

    result = MinerUClient(token="token").extract_archive(
        archive.getvalue(), tmp_path / "out", batch_id="batch"
    )

    assert result.model_json == [{"layout": "question"}]
    assert (tmp_path / "out" / "paper_origin.pdf").read_bytes().startswith(b"%PDF")
    assert (tmp_path / "out" / "layout.json").is_file()


@pytest.mark.parametrize(
    "member",
    [
        "nested/paper_origin.pdf",
        "nested/layout.json",
        "images/paper_origin.pdf",
        "page_images/layout.json",
        "nested/pages/layout.json",
        "paper_origin.pdf/",
        "layout.json/",
    ],
)
def test_extract_archive_rejects_non_file_or_nested_root_only_outputs(
    tmp_path, member
):
    """确认根级产物出现在嵌套或图片目录下时按不安全归档拒绝且不留输出目录。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("full.md", "# 试卷")
        zipped.writestr("content_list.json", "[]")
        zipped.writestr("model.json", "[]")
        zipped.writestr(member, "unexpected")

    with pytest.raises(MinerUError) as raised:
        MinerUClient(token="token").extract_archive(
            archive.getvalue(), tmp_path / "out", batch_id="batch"
        )

    assert raised.value.code == "MINERU_ARCHIVE_UNSAFE"
    assert not (tmp_path / "out").exists()


def test_extract_archive_exposes_raw_json_paths(tmp_path):
    """确认解包结果暴露需要归档的原始 JSON 路径。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("full.md", "# 试卷\n\n完整内容")
        zipped.writestr(
            "content_list.json",
            '[{"page_idx": 0, "type": "text", "text": "完整内容"}]',
        )
        zipped.writestr("model.json", '[{"layout": "question"}]')

    result = MinerUClient(token="token").extract_archive(
        archive.getvalue(), tmp_path / "out", batch_id="batch"
    )

    assert [path.name for path in result.raw_json_paths] == ["model.json"]


def test_extract_archive_requires_model_json(tmp_path):
    """确认缺少 model.json 时按产物不完整报不可重试错误。"""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zipped:
        zipped.writestr("full.md", "# 试卷\n\n完整内容")
        zipped.writestr(
            "content_list.json",
            '[{"page_idx": 0, "type": "text", "text": "完整内容"}]',
        )

    with pytest.raises(MinerUError) as raised:
        MinerUClient(token="token").extract_archive(
            archive.getvalue(), tmp_path / "out", batch_id="batch"
        )

    assert raised.value.code == "MINERU_OUTPUT_INCOMPLETE"
    assert raised.value.retryable is False


def test_invalid_json_response_is_not_retryable():
    """确认响应体不是合法 JSON 时抛不可重试的 MINERU_RESPONSE_INVALID。"""
    response = httpx.Response(
        200,
        content=b"not-json",
        request=httpx.Request("GET", "https://mineru.example/result"),
    )

    with pytest.raises(MinerUError) as raised:
        MinerUClient(token="token")._json_response(response)

    assert raised.value.code == "MINERU_RESPONSE_INVALID"
    assert raised.value.retryable is False


@pytest.mark.asyncio
async def test_temporary_http_failure_remains_retryable(monkeypatch):
    """确认临时 5xx 报可重试的 MINERU_HTTP_TEMPORARY。"""
    response = httpx.Response(
        503,
        request=httpx.Request("GET", "https://mineru.example/result"),
    )

    client = MinerUClient(
        base_url="https://mineru.example",
        token="token",
        retry_backoff_seconds=0,
        resolver=SequencedResolver([["93.184.216.34"]] * 3),
        transport_factory=lambda target: httpx.MockTransport(
            lambda request: response
        ),
    )

    with pytest.raises(MinerUError) as raised:
        await client._request_with_retry(
            None, "GET", "https://mineru.example/result"
        )

    assert raised.value.code == "MINERU_HTTP_TEMPORARY"
    assert raised.value.retryable is True


@pytest.mark.asyncio
async def test_retry_backoff_waits_seconds_level_exponential_delays(monkeypatch):
    """确认 429 重试按秒级指数退避等待 1s、2s 后耗尽重试。"""
    delays: list[float] = []

    async def recording_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(
        "app.pipeline.mineru_client.asyncio.sleep", recording_sleep
    )

    client = MinerUClient(
        base_url="https://mineru.example",
        token="token",
        resolver=SequencedResolver([["93.184.216.34"]] * 3),
        transport_factory=lambda target: httpx.MockTransport(
            lambda request: httpx.Response(429, request=request)
        ),
    )

    with pytest.raises(MinerUError) as raised:
        await client._request_with_retry(
            None, "GET", "https://mineru.example/result"
        )

    assert raised.value.code == "MINERU_HTTP_TEMPORARY"
    assert delays == [1.0, 2.0]


@pytest.mark.asyncio
async def test_retry_revalidates_dns_and_blocks_rebinding_before_connect():
    """确认重试前重新校验 DNS，遇到重绑定直接报 MINERU_URL_UNSAFE 且不再连接。"""
    resolver = SequencedResolver([["93.184.216.34"], ["127.0.0.1"]])
    requests = 0

    def transport_factory(target):
        async def handler(request):
            nonlocal requests
            requests += 1
            return httpx.Response(503, request=request)

        return httpx.MockTransport(handler)

    client = MinerUClient(
        base_url="https://mineru.example",
        token="token",
        retry_backoff_seconds=0,
        resolver=resolver,
        transport_factory=transport_factory,
    )

    with pytest.raises(MinerUError) as raised:
        await client._request_with_retry(
            None, "GET", "https://mineru.example/result"
        )

    assert raised.value.code == "MINERU_URL_UNSAFE"
    assert requests == 1
    assert resolver.calls == 2


@pytest.mark.asyncio
async def test_pdf_upload_uses_bounded_chunk_reads():
    """确认上传 PDF 时按有界块大小读取文件。"""
    class BoundedSource:
        def __init__(self):
            self.read_sizes = []
            self.chunks = iter([b"pdf-data", b""])

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def read(self, size=-1):
            self.read_sizes.append(size)
            assert size > 0
            return next(self.chunks)

    class FakePath:
        name = "paper.pdf"

        def __init__(self, source):
            self.source = source

        def is_file(self):
            return True

        def stat(self):
            from types import SimpleNamespace
            return SimpleNamespace(st_size=8)

        def open(self, mode):
            assert mode == "rb"
            return self.source

    source = BoundedSource()

    async def handler(request):
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": "batch",
                        "file_urls": ["https://upload.example/file"],
                    },
                },
                request=request,
            )
        assert await request.aread() == b"pdf-data"
        return httpx.Response(200, request=request)

    client = MinerUClient(
        base_url="https://mineru.example",
        token="token",
        resolver=SequencedResolver(
            [["93.184.216.34"], ["93.184.216.35"]]
        ),
        transport_factory=lambda target: httpx.MockTransport(handler),
    )

    assert await client.submit_file(FakePath(source)) == "batch"
    assert source.read_sizes
    assert all(size > 0 for size in source.read_sizes)


@pytest.mark.skipif(sys.platform != "darwin", reason="requires Darwin /dev/fd semantics")
@pytest.mark.asyncio
async def test_pdf_upload_retry_replays_darwin_fd_from_offset_zero(tmp_path):
    """确认在 macOS 上重试上传时 /dev/fd 内容从头重放且不改动原文件偏移。"""
    payload = b"%PDF-1.7\nretry-payload\n%%EOF\n"
    pdf_path = tmp_path / "paper.pdf"
    file_fd = os.open(
        pdf_path,
        os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    os.write(file_fd, payload)
    os.lseek(file_fd, 5, os.SEEK_SET)
    uploads: list[bytes] = []

    async def fd_content():
        for chunk in __import__(
            "app.utils.file_descriptors",
            fromlist=["iter_fd_chunks"],
        ).iter_fd_chunks(file_fd, chunk_size=7):
            yield chunk

    async def handler(request):
        if request.method == "POST":
            return httpx.Response(
                200,
                json={
                    "code": 0,
                    "data": {
                        "batch_id": "batch",
                        "file_urls": ["https://upload.example/file"],
                    },
                },
                request=request,
            )
        uploads.append(await request.aread())
        return httpx.Response(503 if len(uploads) == 1 else 200, request=request)

    client = MinerUClient(
        base_url="https://mineru.example",
        token="token",
        retry_backoff_seconds=0,
        resolver=SequencedResolver([["93.184.216.34"]] * 3),
        transport_factory=lambda target: httpx.MockTransport(handler),
    )
    try:
        assert await client.submit_file(
            Path(f"/dev/fd/{file_fd}"),
            content_factory=fd_content,
        ) == "batch"
        assert uploads == [payload, payload]
        assert os.lseek(file_fd, 0, os.SEEK_CUR) == 5
    finally:
        os.close(file_fd)


@pytest.mark.asyncio
async def test_result_archive_download_streams_and_stops_at_size_limit(
    tmp_path, monkeypatch
):
    """确认结果归档下载流式读取并在超限时中止且删除半成品文件。"""
    class StreamingResponse(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"a" * 6
            yield b"b" * 6

    class StreamingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            return httpx.Response(
                200,
                stream=StreamingResponse(),
                request=request,
            )

    client = MinerUClient(
        token="token",
        max_response_bytes=10,
        resolver=SequencedResolver([["93.184.216.34"]]),
        transport_factory=lambda target: StreamingTransport(),
    )

    with pytest.raises(MinerUError) as raised:
        await client._download_bounded(
            None, "https://files.example/result.zip", None, tmp_path
        )

    assert raised.value.code == "MINERU_RESPONSE_TOO_LARGE"
    assert raised.value.retryable is False
    assert not list(tmp_path.glob("*.zip"))


@pytest.mark.asyncio
async def test_remote_failed_state_is_not_retryable(tmp_path, monkeypatch):
    """确认远端任务状态为 failed 时抛不可重试的 MINERU_REMOTE_FAILED。"""
    response = httpx.Response(
        200,
        json={
            "code": 0,
            "data": {"extract_result": [{"state": "failed"}]},
        },
        request=httpx.Request("GET", "https://mineru.example/result"),
    )

    client = MinerUClient(
        base_url="https://mineru.example",
        token="token",
        resolver=SequencedResolver([["93.184.216.34"]]),
        transport_factory=lambda target: httpx.MockTransport(
            lambda request: response
        ),
    )

    with pytest.raises(MinerUError) as raised:
        await client.poll_result("batch", tmp_path / "out")

    assert raised.value.code == "MINERU_REMOTE_FAILED"
    assert raised.value.retryable is False
