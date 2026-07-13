"""MinerU 安全客户端测试。"""

import io
import zipfile

import pytest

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
    assert not (tmp_path / "escape.md").exists()


def test_extract_archive_rejects_compression_bomb(tmp_path):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("full.md", "A" * 4096)

    client = MinerUClient(token="token", max_archive_uncompressed_bytes=128)
    with pytest.raises(MinerUError) as raised:
        client.extract_archive(archive.getvalue(), tmp_path / "out", batch_id="batch")

    assert raised.value.code == "MINERU_ARCHIVE_TOO_LARGE"
