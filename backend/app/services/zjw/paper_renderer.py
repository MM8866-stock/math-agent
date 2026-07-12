"""组卷网完整 HTML 页面到 PDF 的可注入渲染边界。"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import subprocess
from typing import Protocol

import fitz

from app.services.zjw.script_runtime import zjw_script_path


DEFAULT_VIEWPORT = {
    "width": 960,
    "height": 1400,
    "device_scale_factor": 2,
    "font_family": "Microsoft YaHei, Noto Sans CJK SC, sans-serif",
    "background": "white",
}


class ZjwPaperRenderError(RuntimeError):
    """完整页面无法生成有效 PDF。"""


@dataclass(frozen=True)
class PaperRenderScriptReport:
    """渲染器脚本返回的非敏感摘要。"""

    page_count: int | None = None
    raw: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RenderedPdf:
    """已验证渲染 PDF 的摘要。"""

    page_count: int
    size_bytes: int
    sha256: str


class PaperRenderRunner(Protocol):
    """生产 Playwright 与测试 fake 共用的同步边界。"""

    def render_pdf(
        self,
        *,
        html_path: Path,
        pdf_path: Path,
        viewport: dict,
    ) -> PaperRenderScriptReport:
        """把一个完整 HTML 页面渲染到指定 PDF staging 文件。"""


@dataclass(frozen=True)
class ZjwPlaywrightPaperRunner:
    """调用显式 Node Playwright 脚本渲染完整页面。"""

    script_path: Path = zjw_script_path("render-paper.mjs")
    cwd: Path = Path(".")

    def render_pdf(
        self,
        *,
        html_path: Path,
        pdf_path: Path,
        viewport: dict,
    ) -> PaperRenderScriptReport:
        report_path = pdf_path.with_suffix(".render-report.json")
        command = [
            "node",
            str(self.script_path),
            "--input",
            str(html_path),
            "--output",
            str(pdf_path),
            "--report",
            str(report_path),
            "--viewport-width",
            str(viewport["width"]),
            "--viewport-height",
            str(viewport["height"]),
            "--device-scale-factor",
            str(viewport["device_scale_factor"]),
        ]
        try:
            subprocess.run(
                command,
                cwd=self.cwd,
                check=True,
                text=True,
                capture_output=True,
                timeout=180,
            )
            raw = (
                json.loads(report_path.read_text(encoding="utf-8"))
                if report_path.exists()
                else {}
            )
            return PaperRenderScriptReport(page_count=raw.get("page_count"), raw=raw)
        except Exception as exc:
            raise ZjwPaperRenderError("组卷网页面渲染失败") from exc
        finally:
            report_path.unlink(missing_ok=True)


def render_html_to_pdf(
    *,
    html_path: Path,
    pdf_path: Path,
    runner: PaperRenderRunner,
    viewport: dict | None = None,
) -> RenderedPdf:
    """渲染完整页面并使用 PyMuPDF 验证真实 PDF。"""

    active_viewport = dict(DEFAULT_VIEWPORT | (viewport or {}))
    try:
        report = runner.render_pdf(
            html_path=html_path,
            pdf_path=pdf_path,
            viewport=active_viewport,
        )
        page_count = validate_pdf_readable(
            pdf_path,
            reported_page_count=report.page_count,
        )
        return RenderedPdf(
            page_count=page_count,
            size_bytes=pdf_path.stat().st_size,
            sha256=_sha256_file(pdf_path),
        )
    except ZjwPaperRenderError:
        raise
    except Exception as exc:
        raise ZjwPaperRenderError("组卷网页面渲染失败") from exc


def validate_pdf_readable(
    path: Path,
    *,
    reported_page_count: int | None = None,
) -> int:
    """使用 PyMuPDF 严格验证 PDF 结构和页数。"""

    if not path.exists() or path.stat().st_size == 0:
        raise ZjwPaperRenderError("渲染结果不是有效 PDF")
    try:
        with fitz.open(path) as document:
            page_count = int(document.page_count)
            if (
                not document.is_pdf
                or document.is_repaired
                or page_count < 1
                or document.xref_length() < 2
                or not document.pdf_trailer()
            ):
                raise ZjwPaperRenderError("渲染结果不是有效 PDF")
    except ZjwPaperRenderError:
        raise
    except Exception as exc:
        raise ZjwPaperRenderError("渲染结果不是有效 PDF") from exc
    if reported_page_count is not None and reported_page_count != page_count:
        raise ZjwPaperRenderError("渲染页数校验失败")
    return page_count


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file_obj:
        for chunk in iter(lambda: file_obj.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
