"""识别 B 路的 MinerU 资产要能容忍非位图，不能让整题识别失败。

MinerU 归档根级带原始 PDF（`*_origin.pdf`），`recognition_eval._asset_files` 只跳过
`.json`/`.md`，会把它当资产收进来；`_mineru_image_png` 用 PyMuPDF 打不开 PDF 就抛
`MINERU_IMAGE_INVALID`。生产资产循环此前不捕获它，异常冒泡到 `run_recognition_review`
的兜底分支，整题回滚，任务只报一句 `RECOGNITION_REVIEW_FAILED`（真实样本 job
`59c80c2d-9816-4cf4-97d5-aadb8c350178` 即如此）。

既有 `test_recognition_execution.py` 的 `_mineru_markdown` 替身一律返回空资产列表，
所以这条路径此前从未被覆盖。
"""

import hashlib
import json
import uuid

import fitz
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    File,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.services.imports import recognition_eval
from app.services.imports import recognition_execution as execution
from app.services.imports.stages import extract
from app.services.imports.stages.prepare_pdf import ImportStageError
from tests.conftest import TestSessionLocal, USER_ID
from tests.test_recognition_execution import install

COLUMN_LIMIT = 64


def origin_pdf() -> bytes:
    """真实 MinerU 归档里的根级原始 PDF：PyMuPDF 把它当图片打开必然失败。"""

    document = fitz.open()
    document.new_page(width=8, height=8)
    content = document.tobytes()
    document.close()
    return content


def bitmap() -> bytes:
    """非 PNG 位图（PNM/P6）：必须走 PyMuPDF 转换，不能命中 PNG 直通分支。"""

    document = fitz.open()
    page = document.new_page(width=8, height=8)
    page.draw_rect(fitz.Rect(1, 1, 7, 7), color=(1, 0, 0), fill=(0, 0, 1))
    content = page.get_pixmap().tobytes("pnm")
    document.close()
    assert content.startswith(b"P6"), content[:4]
    return content


class _StubJob:
    def __init__(self):
        self.id = uuid.uuid4()


async def _create_job() -> uuid.UUID:
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={},
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        db.add(batch)
        await db.flush()
        paper = Paper(paper_title="mineru assets", subject="math", source_provider="zjw")
        db.add(paper)
        await db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.extracting_questions,
            stage_states={},
            stage_inputs={},
            stage_outputs={},
        )
        db.add(job)
        await db.commit()
        return job.id


def _mixed_assets(monkeypatch, assets):
    """在 install 的 MinerU 替身之上换掉资产列表，同时保留它与 A 路的栅栏同步。"""

    upstream = recognition_eval._mineru_markdown

    def mineru(key, pdf):
        upstream(key, pdf)
        return "B only OCR", list(assets)

    monkeypatch.setattr(recognition_eval, "_mineru_markdown", mineru)


def test_pdf_asset_is_rejected_by_the_png_converter():
    with pytest.raises(ImportStageError) as info:
        recognition_eval._mineru_image_png(origin_pdf())

    assert info.value.code == "MINERU_IMAGE_INVALID"


def test_bitmap_asset_converts_to_decodable_png():
    rendered = recognition_eval._mineru_image_png(bitmap())

    assert rendered.startswith(b"\x89PNG\r\n\x1a\n")
    decoded = fitz.Pixmap(rendered)
    assert (decoded.width, decoded.height) == (8, 8)


@pytest.mark.asyncio
async def test_assets_loop_skips_pdf_and_writes_the_image(clean_business_tables, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    pdf = origin_pdf()
    image = bitmap()
    job_id = await _create_job()

    async with TestSessionLocal() as db:
        job = await db.get(ImportJob, job_id)
        refs: list[dict] = []
        manifest = await db.run_sync(
            lambda session: execution._store_mineru_assets(
                session,
                job,
                "q0001",
                "b",
                [("q0001_origin.pdf", pdf), ("images/figure.png", image)],
                refs,
            )
        )
        await db.commit()

    assert [item["status"] for item in manifest] == ["skipped", "stored"]
    assert manifest[0] == {
        "index": 0,
        "name": "q0001_origin.pdf",
        "bytes": len(pdf),
        "sha256": hashlib.sha256(pdf).hexdigest(),
        "status": "skipped",
        "reason": "MINERU_IMAGE_INVALID",
    }
    assert len(refs) == 1
    assert manifest[1]["artifact_id"] == refs[0]["artifact_id"]
    assert manifest[1]["sha256"] == hashlib.sha256(image).hexdigest()
    # 产物摘要记的是转换后的 PNG，不是输入位图。
    assert refs[0]["sha256"] != manifest[1]["sha256"]

    async with TestSessionLocal() as db:
        versions = list(
            await db.scalars(
                select(ProcessingArtifact.artifact_version).where(
                    ProcessingArtifact.import_job_id == job_id
                )
            )
        )
        files = list(await db.scalars(select(File).where(File.file_type == "recognition_review")))

    assert versions == [f"q0001-b-mineru-1-{refs[0]['sha256'][:16]}"]
    assert all(len(version) <= COLUMN_LIMIT for version in versions)
    assert [row.sha256 for row in files] == [refs[0]["sha256"]]


@pytest.mark.asyncio
async def test_assets_loop_with_only_bad_assets_writes_nothing(
    clean_business_tables, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    job_id = await _create_job()

    async with TestSessionLocal() as db:
        job = await db.get(ImportJob, job_id)
        refs: list[dict] = []
        manifest = await db.run_sync(
            lambda session: execution._store_mineru_assets(
                session, job, "q0001", "b", [("q0001_origin.pdf", origin_pdf())], refs
            )
        )
        await db.commit()

    assert refs == []
    assert [item["status"] for item in manifest] == ["skipped"]

    async with TestSessionLocal() as db:
        assert (
            list(
                await db.scalars(
                    select(ProcessingArtifact.artifact_version).where(
                        ProcessingArtifact.import_job_id == job_id
                    )
                )
            )
            == []
        )
        assert list(await db.scalars(select(File.sha256))) == []


def test_other_stage_errors_are_not_swallowed(monkeypatch):
    def boom(_content):
        raise ImportStageError("MINERU_QUESTION_EMPTY", "题目解析结果为空", retryable=True)

    monkeypatch.setattr(recognition_eval, "_mineru_image_png", boom)

    with pytest.raises(ImportStageError) as info:
        execution._store_mineru_assets(_StubJob(), _StubJob(), "q0001", "b", [("a.png", b"x")], [])

    assert info.value.code == "MINERU_QUESTION_EMPTY"


def test_storage_failure_is_not_reported_as_a_bad_image(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("storage unavailable")

    monkeypatch.setattr(execution, "persist", boom)

    with pytest.raises(RuntimeError):
        execution._store_mineru_assets(
            _StubJob(), _StubJob(), "q0001", "b", [("a.png", bitmap())], []
        )


def test_b_side_pdf_asset_does_not_fail_the_question(monkeypatch):
    db, _ = install(monkeypatch, a="same", b="same")
    pdf = origin_pdf()
    _mixed_assets(monkeypatch, [("q1_origin.pdf", pdf), ("images/figure.png", bitmap())])

    extract.run_extracting_questions(db, db.job.id)

    assert db.job.current_stage == ImportJobStage.embedding, db.job.error_detail
    assert len(db.candidates) == 1
    entry = db.job.stage_outputs["recognition_review"]["questions"]["q1"]
    assert entry["b"]["status"] == "succeeded"
    assert entry["b"]["result"]["stem_markdown"] == "same"
    assert len(entry["b"]["assets"]) == 1

    raw = json.loads(db.assets[entry["b"]["evidence"]["artifact_id"]])
    assert [item["status"] for item in raw["asset_manifest"]] == ["skipped", "stored"]
    assert raw["asset_manifest"][0]["reason"] == "MINERU_IMAGE_INVALID"
    assert raw["asset_manifest"][0]["name"] == "q1_origin.pdf"
    assert raw["asset_manifest"][0]["sha256"] == hashlib.sha256(pdf).hexdigest()
    assert raw["asset_manifest"][1]["artifact_id"] == entry["b"]["assets"][0]["artifact_id"]
    assert raw["markdown"] == "B only OCR"
    assert raw["result"] == entry["b"]["result"]
    # A 路没有 MinerU 资产，证据形状不变。
    assert "asset_manifest" not in json.loads(db.assets[entry["a"]["evidence"]["artifact_id"]])


def test_b_side_with_only_bad_assets_still_produces_a_candidate(monkeypatch):
    db, _ = install(monkeypatch, a="same", b="same")
    _mixed_assets(monkeypatch, [("q1_origin.pdf", origin_pdf())])

    extract.run_extracting_questions(db, db.job.id)

    assert db.job.current_stage == ImportJobStage.embedding, db.job.error_detail
    assert len(db.candidates) == 1
    entry = db.job.stage_outputs["recognition_review"]["questions"]["q1"]
    assert entry["b"]["assets"] == []
    raw = json.loads(db.assets[entry["b"]["evidence"]["artifact_id"]])
    assert [item["status"] for item in raw["asset_manifest"]] == ["skipped"]
