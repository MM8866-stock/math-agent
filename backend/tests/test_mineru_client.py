"""Tests for MinerU client configuration handling."""

import pytest

from app.pipeline.mineru_client import MinerUClient
from app.utils.errors import BusinessError, ErrorCode


@pytest.mark.asyncio
async def test_mineru_submit_rejects_empty_token_before_http(tmp_path, monkeypatch):
    monkeypatch.delenv("E2E_TEST", raising=False)
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    client = MinerUClient(token="")

    with pytest.raises(BusinessError) as exc_info:
        await client.submit_file(pdf_path)

    assert exc_info.value.code == ErrorCode.OCR_SERVICE_UNAVAILABLE
    assert "MinerU token is not configured" in exc_info.value.message
