"""Whole-paper rendering orchestration for ZJW source papers."""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
from typing import Protocol
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_source_paper import ZjwSourcePaper
from app.services.content_hash import sha256_file
from app.services.zjw.asset_localizer import AssetDownloader, LocalizedHtml, localize_html_assets
from app.services.zjw.parser import ParsedPaper
from app.services.zjw.script_runtime import zjw_script_path
from app.services.zjw.storage_paths import ZjwArtifactPaths


PAPER_RENDER_VERSION = "zjw-paper-render-v1"
DEFAULT_VIEWPORT = {
    "width": 960,
    "height": 1400,
    "device_scale_factor": 2,
    "font_family": "Microsoft YaHei, Noto Sans CJK SC, sans-serif",
    "background": "white",
}


class ZjwPaperRenderError(RuntimeError):
    """Raised when a whole-paper render cannot produce a readable PDF."""


@dataclass(frozen=True)
class PaperRenderScriptReport:
    """Output returned by a Playwright paper renderer."""

    page_count: int | None = None
    raw: dict = field(default_factory=dict)


class PaperRenderRunner(Protocol):
    """Renderer boundary implemented by Playwright or tests."""

    def render_pdf(
        self,
        *,
        html_path: Path,
        pdf_path: Path,
        viewport: dict,
    ) -> PaperRenderScriptReport:
        """Render one normalized HTML file to a PDF."""


@dataclass(frozen=True)
class ZjwPlaywrightPaperRunner:
    """Run the explicit Node Playwright paper-render script."""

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
        subprocess.run(command, cwd=self.cwd, check=True, text=True, capture_output=True, timeout=180)
        raw = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
        return PaperRenderScriptReport(page_count=raw.get("page_count"), raw=raw)


async def render_parsed_paper(
    db: AsyncSession,
    *,
    paper: ZjwSourcePaper,
    parsed_paper: ParsedPaper,
    source_version: int,
    import_batch_id: uuid.UUID,
    origin_input_id: uuid.UUID,
    artifact_paths: ZjwArtifactPaths,
    runner: PaperRenderRunner,
    asset_downloader: AssetDownloader | None = None,
    viewport: dict | None = None,
) -> ZjwPaperRender:
    """Render one parsed ZJW paper and persist a versioned render row."""

    render_id = uuid.uuid4()
    active_viewport = dict(DEFAULT_VIEWPORT | (viewport or {}))
    asset_dir = artifact_paths.render_asset_dir(paper.tenant_id, paper.id, render_id)
    normalized_html_path = artifact_paths.render_normalized_html_path(
        paper.tenant_id, paper.id, render_id
    )
    pdf_path = artifact_paths.render_pdf_path(paper.tenant_id, paper.id, render_id)
    render_root = normalized_html_path.parent

    localized = localize_html_assets(
        build_whole_paper_html(parsed_paper),
        base_url=parsed_paper.source_url or paper.url,
        asset_dir=asset_dir,
        storage_root=artifact_paths.base_dir,
        downloader=asset_downloader,
        fail_on_missing=False,
    )
    render_hash = compute_render_hash(localized)

    existing = await _find_existing_render(
        db,
        tenant_id=paper.tenant_id,
        paper_id=paper.id,
        source_version=source_version,
        render_hash=render_hash,
    )
    if existing:
        shutil.rmtree(render_root, ignore_errors=True)
        return existing

    render_root.mkdir(parents=True, exist_ok=True)
    normalized_html_path.write_text(localized.html, encoding="utf-8")

    row = ZjwPaperRender(
        id=render_id,
        tenant_id=paper.tenant_id,
        paper_id=paper.id,
        import_batch_id=import_batch_id,
        origin_input_id=origin_input_id,
        source_version=source_version,
        render_version=PAPER_RENDER_VERSION,
        normalized_html_path=str(normalized_html_path),
        asset_dir=str(asset_dir),
        asset_manifest_json=localized.manifest,
        pdf_path=str(pdf_path),
        render_hash=render_hash,
        viewport_json=active_viewport,
        status="rendered",
    )
    db.add(row)

    try:
        report = runner.render_pdf(
            html_path=normalized_html_path,
            pdf_path=pdf_path,
            viewport=active_viewport,
        )
        row.page_count = validate_pdf_readable(pdf_path, reported_page_count=report.page_count)
        row.pdf_hash = sha256_file(pdf_path)
        paper.status = "rendered"
        paper.error_code = None
        paper.error_message = None
    except Exception as exc:
        row.status = "failed"
        row.error_code = "ZJW_RENDER_FAILED"
        row.error_message = str(exc)
        raise ZjwPaperRenderError(str(exc)) from exc

    await db.flush()
    return row


def build_whole_paper_html(parsed_paper: ParsedPaper) -> str:
    """Build a normalized whole-paper HTML document from parser output."""

    title = _escape_html(parsed_paper.title or "组卷网来源试卷")
    body = "\n".join(_question_section_html(question) for question in parsed_paper.questions)
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <title>{title}</title>
  <style>
    body {{ font-family: "Microsoft YaHei", "Noto Sans CJK SC", sans-serif; color: #111; }}
    main {{ width: 840px; margin: 0 auto; }}
    h1 {{ font-size: 24px; margin: 24px 0; text-align: center; }}
    section.zjw-render-question {{ break-inside: avoid; margin: 18px 0; padding-bottom: 12px; border-bottom: 1px solid #ddd; }}
    .zjw-render-meta {{ color: #555; font-size: 13px; margin-bottom: 8px; }}
    img {{ max-width: 100%; }}
    table {{ border-collapse: collapse; width: 100%; }}
    td, th {{ border: 1px solid #ccc; padding: 4px 6px; }}
  </style>
</head>
<body><main>
  <h1>{title}</h1>
  {body}
</main></body>
</html>"""


def compute_render_hash(localized: LocalizedHtml) -> str:
    """Compute a stable render hash independent of render id paths."""

    payload = {
        "render_version": PAPER_RENDER_VERSION,
        "html": localized.html,
        "assets": localized.manifest["assets"],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_pdf_readable(path: Path, *, reported_page_count: int | None = None) -> int:
    """Validate that a rendered PDF is readable enough for MinerU input."""

    if not path.exists() or path.stat().st_size == 0:
        raise ZjwPaperRenderError("rendered PDF is missing or empty")
    try:
        import fitz  # type: ignore[import-not-found]
    except ModuleNotFoundError:
        return _validate_pdf_fallback(path, reported_page_count=reported_page_count)

    with fitz.open(path) as doc:  # type: ignore[no-untyped-call]
        page_count = int(doc.page_count)
    if page_count < 1:
        raise ZjwPaperRenderError("rendered PDF has no pages")
    return page_count


async def _find_existing_render(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    paper_id: uuid.UUID,
    source_version: int,
    render_hash: str,
) -> ZjwPaperRender | None:
    result = await db.execute(
        select(ZjwPaperRender).where(
            ZjwPaperRender.tenant_id == tenant_id,
            ZjwPaperRender.paper_id == paper_id,
            ZjwPaperRender.source_version == source_version,
            ZjwPaperRender.render_hash == render_hash,
        )
    )
    return result.scalar_one_or_none()


def _question_section_html(question) -> str:
    no = _escape_html(question.display_question_no or question.question_no or str(question.source_order))
    meta_parts = [f"题号 {no}"]
    if question.question_type_source:
        meta_parts.append(_escape_html(question.question_type_source))
    if question.difficulty_hint:
        meta_parts.append(f"难度：{_escape_html(question.difficulty_hint)}")
    meta = " / ".join(meta_parts)
    answer = f"<div class=\"zjw-render-answer\"><strong>答案</strong>{question.answer_html}</div>" if question.answer_html else ""
    solution = (
        f"<div class=\"zjw-render-solution\"><strong>解析</strong>{question.solution_html}</div>"
        if question.solution_html
        else ""
    )
    return f"""<section class="zjw-render-question" data-source-order="{question.source_order}">
  <div class="zjw-render-meta">{meta}</div>
  <div class="zjw-render-content">{question.content_html}</div>
  {answer}
  {solution}
</section>"""


def _validate_pdf_fallback(path: Path, *, reported_page_count: int | None) -> int:
    data = path.read_bytes()
    if not data.startswith(b"%PDF") or b"%%EOF" not in data[-2048:]:
        raise ZjwPaperRenderError("rendered PDF does not look like a PDF")
    page_count = reported_page_count or len(re.findall(rb"/Type\s*/Page(?!s)", data))
    if page_count < 1:
        raise ZjwPaperRenderError("rendered PDF has no detectable pages")
    return page_count


def _escape_html(value: str) -> str:
    return (
        value.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
