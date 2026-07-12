"""组卷网完整页面 PDF 渲染边界测试。"""

from pathlib import Path

import fitz
import pytest

from app.services.zjw.paper_renderer import (
    PaperRenderScriptReport,
    ZjwPaperRenderError,
    render_html_to_pdf,
    validate_pdf_readable,
)


class FakePaperRenderRunner:
    def __init__(self, *, reported_page_count: int | None = 1):
        self.calls = 0
        self.reported_page_count = reported_page_count

    def render_pdf(self, *, html_path: Path, pdf_path: Path, viewport: dict):
        self.calls += 1
        assert html_path.read_text(encoding="utf-8") == "<html>完整页面</html>"
        assert viewport["width"] == 960
        pdf_path.write_bytes(_pdf_bytes())
        return PaperRenderScriptReport(page_count=self.reported_page_count, raw={})


def test_render_html_to_pdf_uses_injected_runner_and_returns_verified_summary(tmp_path):
    html_path = tmp_path / "source.html"
    pdf_path = tmp_path / "paper.pdf"
    html_path.write_text("<html>完整页面</html>", encoding="utf-8")
    runner = FakePaperRenderRunner()

    result = render_html_to_pdf(
        html_path=html_path,
        pdf_path=pdf_path,
        runner=runner,
    )

    assert runner.calls == 1
    assert result.page_count == 1
    assert result.size_bytes == pdf_path.stat().st_size
    assert len(result.sha256) == 64


def test_validate_pdf_readable_rejects_fake_pdf(tmp_path):
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\nnot a real pdf\n%%EOF\n")

    with pytest.raises(ZjwPaperRenderError):
        validate_pdf_readable(pdf_path)


def test_render_html_to_pdf_rejects_reported_page_mismatch(tmp_path):
    html_path = tmp_path / "source.html"
    pdf_path = tmp_path / "paper.pdf"
    html_path.write_text("<html>完整页面</html>", encoding="utf-8")

    with pytest.raises(ZjwPaperRenderError):
        render_html_to_pdf(
            html_path=html_path,
            pdf_path=pdf_path,
            runner=FakePaperRenderRunner(reported_page_count=2),
        )


def _pdf_bytes() -> bytes:
    document = fitz.open()
    document.new_page()
    content = document.tobytes()
    document.close()
    return content
