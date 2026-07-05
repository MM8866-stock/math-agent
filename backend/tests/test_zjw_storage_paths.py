"""Tests for versioned ZJW artifact storage paths."""

import uuid

import pytest

from app.services.zjw.storage_paths import ZjwArtifactPaths, ZjwStoragePathError


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
PAPER_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
QUESTION_ID = uuid.UUID("00000000-0000-0000-0000-000000000003")
RENDER_ID = uuid.UUID("00000000-0000-0000-0000-000000000004")
SPLIT_RUN_ID = uuid.UUID("00000000-0000-0000-0000-000000000005")
BATCH_ID = uuid.UUID("00000000-0000-0000-0000-000000000006")


def test_zjw_storage_paths_are_versioned_and_do_not_overlap(tmp_path):
    paths = ZjwArtifactPaths(tmp_path)

    v1_raw = paths.paper_raw_html_path(TENANT_ID, PAPER_ID, 1)
    v2_raw = paths.paper_raw_html_path(TENANT_ID, PAPER_ID, 2)
    v1_preview = paths.question_preview_png_path(TENANT_ID, PAPER_ID, 1, QUESTION_ID)
    v2_preview = paths.question_preview_png_path(TENANT_ID, PAPER_ID, 2, QUESTION_ID)

    assert v1_raw == (
        tmp_path
        / "zjw"
        / "tenants"
        / str(TENANT_ID)
        / "papers"
        / str(PAPER_ID)
        / "versions"
        / "1"
        / "raw.html"
    )
    assert v2_raw != v1_raw
    assert v1_preview.name == "preview.png"
    assert v1_preview.parent != v2_preview.parent
    assert str(v1_preview).startswith(str(tmp_path.resolve()))


def test_zjw_storage_paths_cover_batch_render_and_split_artifacts(tmp_path):
    paths = ZjwArtifactPaths(tmp_path)

    assert paths.batch_report_path(TENANT_ID, BATCH_ID).parts[-3:] == (
        "batches",
        str(BATCH_ID),
        "export-report.json",
    )
    assert paths.render_normalized_html_path(TENANT_ID, PAPER_ID, RENDER_ID).parts[-2:] == (
        str(RENDER_ID),
        "normalized-paper.html",
    )
    assert paths.render_asset_dir(TENANT_ID, PAPER_ID, RENDER_ID).parts[-2:] == (
        str(RENDER_ID),
        "assets",
    )
    assert paths.render_pdf_path(TENANT_ID, PAPER_ID, RENDER_ID).parts[-2:] == (
        str(RENDER_ID),
        "paper.pdf",
    )
    assert paths.split_report_path(TENANT_ID, PAPER_ID, SPLIT_RUN_ID).parts[-2:] == (
        str(SPLIT_RUN_ID),
        "split-report.json",
    )
    assert paths.split_question_markdown_path(
        TENANT_ID,
        PAPER_ID,
        SPLIT_RUN_ID,
        QUESTION_ID,
    ).name == f"question-{QUESTION_ID}.md"


def test_zjw_storage_paths_reject_invalid_path_segments(tmp_path):
    paths = ZjwArtifactPaths(tmp_path)

    with pytest.raises(ZjwStoragePathError):
        paths.paper_raw_html_path("../bad", PAPER_ID, 1)
    with pytest.raises(ZjwStoragePathError):
        paths.paper_raw_html_path(TENANT_ID, PAPER_ID, 0)
