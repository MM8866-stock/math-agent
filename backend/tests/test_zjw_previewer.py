"""Tests for ZJW question preview generation."""

import uuid

from app.models.zjw_source_question import ZjwSourceQuestion
from app.services.zjw.previewer import generate_question_preview


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


class FakePreviewRunner:
    def render_png(self, *, html_path, png_path):
        png_path.write_bytes(b"\x89PNG\r\n\x1a\nfake")
        return {"fake": True}


class FailingPreviewRunner:
    def render_png(self, *, html_path, png_path):
        raise RuntimeError("preview failed")


def test_generate_question_preview_updates_paths_and_status(tmp_path):
    question = _source_question()

    result = generate_question_preview(
        source_question=question,
        question_html="<p>1. 题干</p>",
        preview_html_path=tmp_path / "preview.html",
        preview_png_path=tmp_path / "preview.png",
        runner=FakePreviewRunner(),
    )

    assert result.succeeded is True
    assert question.status == "previewed"
    assert question.preview_html_path.endswith("preview.html")
    assert question.preview_png_path.endswith("preview.png")
    assert (tmp_path / "preview.png").exists()


def test_generate_question_preview_failure_only_marks_question_warning(tmp_path):
    question = _source_question()

    result = generate_question_preview(
        source_question=question,
        question_html="<p>1. 题干</p>",
        preview_html_path=tmp_path / "preview.html",
        preview_png_path=tmp_path / "preview.png",
        runner=FailingPreviewRunner(),
    )

    assert result.succeeded is False
    assert question.status == "parsed"
    assert question.error_code == "ZJW_PREVIEW_FAILED"
    assert "preview_failed" in question.quality_flags_json
    assert not (tmp_path / "preview.png").exists()


def _source_question() -> ZjwSourceQuestion:
    return ZjwSourceQuestion(
        tenant_id=TENANT_ID,
        paper_id=uuid.uuid4(),
        import_batch_id=uuid.uuid4(),
        origin_input_id=uuid.uuid4(),
        source_site="zujuan.xkw.com",
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
        source_version=1,
        is_current=True,
        source_order=1,
        question_no="1",
        question_no_norm=1,
        raw_html_path="raw.html",
        dom_hash="a" * 64,
        status="parsed",
    )
