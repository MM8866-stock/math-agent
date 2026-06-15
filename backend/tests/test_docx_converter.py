import subprocess

import pytest

from app.pipeline import docx_converter
from app.pipeline.docx_converter import DocxConversionError, convert_docx_to_pdf
from app.tasks.parse_tasks import _should_retry_docx_as_pdf
from app.utils.errors import BusinessError, ErrorCode


def test_convert_docx_to_pdf_uses_libreoffice(monkeypatch, tmp_path):
    source = tmp_path / "讲义.docx"
    source.write_bytes(b"PK\x03\x04fake docx")
    output_dir = tmp_path / "out"
    fake_soffice = tmp_path / "soffice.exe"
    fake_soffice.write_text("", encoding="utf-8")

    monkeypatch.setattr(docx_converter.settings, "LIBREOFFICE_PATH", str(fake_soffice))

    def fake_run(command, **kwargs):
        assert command[0] == str(fake_soffice)
        assert "--headless" in command
        assert "--convert-to" in command
        assert "pdf" in command
        assert str(source.resolve()) in command
        output_dir.joinpath("讲义.pdf").write_bytes(b"%PDF")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(docx_converter.subprocess, "run", fake_run)

    result = convert_docx_to_pdf(source, output_dir)

    assert result == output_dir / "讲义.pdf"


def test_convert_docx_to_pdf_requires_libreoffice(monkeypatch, tmp_path):
    source = tmp_path / "worksheet.docx"
    source.write_bytes(b"PK\x03\x04fake docx")
    monkeypatch.setattr(docx_converter.settings, "LIBREOFFICE_PATH", "")
    monkeypatch.setattr(docx_converter.shutil, "which", lambda _name: None)
    monkeypatch.setattr(docx_converter.Path, "exists", lambda _self: False)

    with pytest.raises(DocxConversionError, match="LibreOffice"):
        convert_docx_to_pdf(source, tmp_path / "out")


def test_docx_fallback_is_used_for_format_failures():
    error = BusinessError(
        ErrorCode.OCR_SERVICE_UNAVAILABLE,
        "MinerU parse failed: unsupported docx format",
    )

    assert _should_retry_docx_as_pdf(error) is True


def test_docx_fallback_skips_auth_failures():
    error = BusinessError(
        ErrorCode.OCR_SERVICE_UNAVAILABLE,
        "MinerU submit failed: 403 token expired",
    )

    assert _should_retry_docx_as_pdf(error) is False
