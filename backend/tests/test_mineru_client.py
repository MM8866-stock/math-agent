"""MinerU 安全客户端测试。"""

import io
import socket
import zipfile

import pytest
import httpx

from app.config import settings
from app.pipeline.mineru_client import MinerUClient, MinerUError


@pytest.mark.asyncio
async def test_mineru_submit_rejects_empty_token_before_http(tmp_path, monkeypatch):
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


def test_extract_archive_rejects_zip_slip(tmp_path):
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
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("full.md", "A" * 4096)

    client = MinerUClient(token="token", max_archive_uncompressed_bytes=128)
    with pytest.raises(MinerUError) as raised:
        client.extract_archive(archive.getvalue(), tmp_path / "out", batch_id="batch")

    assert raised.value.code == "MINERU_ARCHIVE_TOO_LARGE"
    assert raised.value.retryable is False


def test_invalid_json_response_is_not_retryable():
    response = httpx.Response(
        200,
        content=b"not-json",
        request=httpx.Request("GET", "https://mineru.example/result"),
    )

    with pytest.raises(MinerUError) as raised:
        MinerUClient(token="token")._json_response(response)

    assert raised.value.code == "MINERU_RESPONSE_INVALID"
    assert raised.value.retryable is False


@pytest.mark.parametrize(
    ("errno", "retryable"),
    [
        pytest.param(socket.EAI_AGAIN, True, id="temporary")
        if hasattr(socket, "EAI_AGAIN")
        else pytest.param(0, True, marks=pytest.mark.skip, id="temporary-unavailable"),
        pytest.param(socket.EAI_NONAME, False, id="permanent")
        if hasattr(socket, "EAI_NONAME")
        else pytest.param(0, False, marks=pytest.mark.skip, id="permanent-unavailable"),
    ],
)
def test_dns_failure_retryability_follows_errno(monkeypatch, errno, retryable):
    def fail_dns(*args, **kwargs):
        raise socket.gaierror(errno, "dns failed")

    monkeypatch.setattr("app.pipeline.mineru_client.socket.getaddrinfo", fail_dns)

    with pytest.raises(MinerUError) as raised:
        MinerUClient(base_url="https://mineru.example", token="token")._validate_url(
            "https://mineru.example"
        )

    assert raised.value.code == "MINERU_DNS_FAILED"
    assert raised.value.retryable is retryable


@pytest.mark.asyncio
async def test_temporary_http_failure_remains_retryable(monkeypatch):
    response = httpx.Response(
        503,
        request=httpx.Request("GET", "https://mineru.example/result"),
    )

    class FakeHttpClient:
        async def request(self, method, url, **kwargs):
            return response

    client = MinerUClient(base_url="https://mineru.example", token="token")
    monkeypatch.setattr(client, "_validate_url", lambda *args, **kwargs: None)

    with pytest.raises(MinerUError) as raised:
        await client._request_with_retry(
            FakeHttpClient(), "GET", "https://mineru.example/result"
        )

    assert raised.value.code == "MINERU_HTTP_TEMPORARY"
    assert raised.value.retryable is True


@pytest.mark.asyncio
async def test_result_archive_download_streams_and_stops_at_size_limit(
    tmp_path, monkeypatch
):
    class StreamingResponse:
        status_code = 200
        headers = {}

        async def aiter_bytes(self):
            yield b"a" * 6
            yield b"b" * 6

        @property
        def content(self):
            raise AssertionError("streaming download must not access response.content")

    class StreamContext:
        async def __aenter__(self):
            return StreamingResponse()

        async def __aexit__(self, exc_type, exc, traceback):
            return False

    class FakeHttpClient:
        def stream(self, method, url, **kwargs):
            assert method == "GET"
            return StreamContext()

    client = MinerUClient(token="token", max_response_bytes=10)
    monkeypatch.setattr(client, "_validate_url", lambda *args, **kwargs: None)

    with pytest.raises(MinerUError) as raised:
        await client._download_bounded(
            FakeHttpClient(), "https://files.example/result.zip", None, tmp_path
        )

    assert raised.value.code == "MINERU_RESPONSE_TOO_LARGE"
    assert raised.value.retryable is False
    assert not list(tmp_path.glob("*.zip"))


@pytest.mark.asyncio
async def test_remote_failed_state_is_not_retryable(tmp_path, monkeypatch):
    response = httpx.Response(
        200,
        json={
            "code": 0,
            "data": {"extract_result": [{"state": "failed"}]},
        },
        request=httpx.Request("GET", "https://mineru.example/result"),
    )

    class FakeHttpClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, traceback):
            return False

        async def request(self, method, url, **kwargs):
            return response

    monkeypatch.setattr("app.pipeline.mineru_client.httpx.AsyncClient", lambda **kwargs: FakeHttpClient())
    client = MinerUClient(base_url="https://mineru.example", token="token")
    monkeypatch.setattr(client, "_validate_url", lambda *args, **kwargs: None)

    with pytest.raises(MinerUError) as raised:
        await client.poll_result("batch", tmp_path / "out")

    assert raised.value.code == "MINERU_REMOTE_FAILED"
    assert raised.value.retryable is False
