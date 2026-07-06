"""Tests for ZJW whole-paper rendering orchestration."""

from pathlib import Path
import uuid

import pytest

from app.models.import_batch import ImportBatch
from app.services.zjw.paper_renderer import (
    PaperRenderScriptReport,
    render_parsed_paper,
    validate_pdf_readable,
)
from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.storage_paths import ZjwArtifactPaths
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


class FakePaperRenderRunner:
    def __init__(self):
        self.calls = 0

    def render_pdf(self, *, html_path, pdf_path, viewport):
        self.calls += 1
        assert html_path.exists()
        pdf_path.write_bytes(_minimal_pdf_bytes())
        return PaperRenderScriptReport(page_count=1, raw={"fake": True})


async def _create_paper(db_session, *, batch_name="zjw-render"):
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name=batch_name,
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()
    url_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        input_mode="manual_single",
    )
    resolution = await link_or_create_source_paper(db_session, url_input=url_input, title="渲染试卷")
    return batch, url_input, resolution.paper


@pytest.mark.asyncio
async def test_render_parsed_paper_persists_pdf_and_dedupes_within_source_version(
    db_session, tmp_path
):
    batch, url_input, paper = await _create_paper(db_session)
    parsed = parse_zjw_html(
        (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8"),
        source_url=paper.url,
        source_version=1,
    )
    paths = ZjwArtifactPaths(tmp_path)
    runner = FakePaperRenderRunner()

    first = await render_parsed_paper(
        db_session,
        paper=paper,
        parsed_paper=parsed,
        source_version=1,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        artifact_paths=paths,
        runner=runner,
        asset_downloader=_fake_asset_downloader,
    )
    second = await render_parsed_paper(
        db_session,
        paper=paper,
        parsed_paper=parsed,
        source_version=1,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        artifact_paths=paths,
        runner=runner,
        asset_downloader=_fake_asset_downloader,
    )

    assert first.id == second.id
    assert runner.calls == 1
    assert first.status == "rendered"
    assert first.page_count == 1
    assert first.pdf_hash
    assert Path(first.normalized_html_path).exists()
    assert Path(first.pdf_path).exists()
    assert paper.status == "rendered"


@pytest.mark.asyncio
async def test_render_parsed_paper_keeps_refresh_version_even_when_hash_matches(
    db_session, tmp_path
):
    batch, url_input, paper = await _create_paper(db_session, batch_name="zjw-render-refresh")
    html = (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8")
    paths = ZjwArtifactPaths(tmp_path)
    runner = FakePaperRenderRunner()

    v1 = await render_parsed_paper(
        db_session,
        paper=paper,
        parsed_paper=parse_zjw_html(html, source_url=paper.url, source_version=1),
        source_version=1,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        artifact_paths=paths,
        runner=runner,
        asset_downloader=_fake_asset_downloader,
    )
    v2 = await render_parsed_paper(
        db_session,
        paper=paper,
        parsed_paper=parse_zjw_html(html, source_url=paper.url, source_version=2),
        source_version=2,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        artifact_paths=paths,
        runner=runner,
        asset_downloader=_fake_asset_downloader,
    )

    assert v1.id != v2.id
    assert v1.render_hash == v2.render_hash
    assert v2.source_version == 2
    assert runner.calls == 2


def test_validate_pdf_readable_uses_structural_fallback(tmp_path):
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(_minimal_pdf_bytes())

    assert validate_pdf_readable(pdf_path, reported_page_count=1) == 1


@pytest.mark.asyncio
async def test_render_parsed_paper_degrades_missing_formula_image_to_warning(
    db_session, tmp_path
):
    batch, url_input, paper = await _create_paper(db_session, batch_name="zjw-render-missing-asset")
    html = """<!doctype html>
    <html><head><title>缺图试卷</title></head><body>
      <article class="zjw-question" data-no="1" data-type="填空题">
        <p>1. 计算 <img src="/quesimg/Upload/formula/missing.png" alt="公式"></p>
      </article>
    </body></html>
    """
    paths = ZjwArtifactPaths(tmp_path)
    runner = FakePaperRenderRunner()

    def failing_downloader(_url: str) -> bytes:
        raise RuntimeError("formula image unavailable")

    render = await render_parsed_paper(
        db_session,
        paper=paper,
        parsed_paper=parse_zjw_html(html, source_url=paper.url, source_version=1),
        source_version=1,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        artifact_paths=paths,
        runner=runner,
        asset_downloader=failing_downloader,
    )

    assert render.status == "rendered"
    assert render.pdf_hash
    assert runner.calls == 1
    assert "asset_localize_failed:https://zujuan.xkw.com/quesimg/Upload/formula/missing.png" in (
        render.asset_manifest_json["warnings"]
    )
    assert 'data-zjw-missing-asset="true"' in Path(render.normalized_html_path).read_text(
        encoding="utf-8"
    )


def _minimal_pdf_bytes() -> bytes:
    chunks = [
        b"%PDF-1.4\n",
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 200] >>\nendobj\n",
    ]
    offsets = []
    cursor = 0
    for chunk in chunks:
        offsets.append(cursor)
        cursor += len(chunk)
    xref_start = cursor
    xref = [b"xref\n0 4\n", b"0000000000 65535 f \n"]
    xref.extend(f"{offset:010d} 00000 n \n".encode() for offset in offsets[1:])
    trailer = b"trailer\n<< /Root 1 0 R /Size 4 >>\nstartxref\n" + str(xref_start).encode()
    return b"".join(chunks + xref + [trailer, b"\n%%EOF\n"])


def _fake_asset_downloader(url: str) -> bytes:
    return f"fake asset: {url}".encode()
