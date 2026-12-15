"""第二批导入优化回归测试：SQL 日志解耦、定位参考图 JPEG 瘦身、mineru-region-v1 relocate 复用 MinerU 产物。"""

from __future__ import annotations

import hashlib
import uuid
from copy import deepcopy
from datetime import datetime, timezone

import pymupdf
import pytest

from app.config import Settings
from app.models import (
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.artifact_versions import (
    MINERU_ARTIFACT_VERSION,
    STANDARD_PDF_ARTIFACT_VERSION,
)
from app.services.imports.mineru_snapshot import (
    mineru_config_snapshot,
    mineru_fingerprint,
)
from app.services.imports.question_crops import (
    render_layout_reference_page,
    render_page_preview,
)
from app.services.imports.recognition import (
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
)
from app.services.imports.reprocessing import (
    _load_reusable_mineru_artifacts,
    create_reprocess_job,
    reprocess_plan,
)
from app.services.imports.stages.layout import _layout_content, _reference_pages
from app.utils.errors import BusinessError
from app.api.dependencies import Identity, UserRole


def _sample_pdf_bytes(pages: int = 2) -> bytes:
    with pymupdf.open() as doc:
        for i in range(1, pages + 1):
            page = doc.new_page(width=595, height=842)
            for row in range(20):
                page.insert_text(
                    (50, 50 + row * 35),
                    f"Page {i} Line {row}: Solve 2^x + 4^x = 6 and find domain of f(x).",
                    fontsize=12,
                )
        return doc.tobytes()


def test_sqlalchemy_echo_decoupled_from_debug():
    s = Settings.model_construct(DEBUG=True, SQLALCHEMY_ECHO=False)
    assert s.DEBUG is True
    assert s.SQLALCHEMY_ECHO is False


def test_layout_reference_pages_use_compact_jpeg_and_correct_mime():
    pdf = _sample_pdf_bytes(pages=2)
    png_page = render_page_preview(pdf, 1)
    jpg_page = render_layout_reference_page(pdf, 1)
    assert png_page.startswith(b"\x89PNG")
    assert jpg_page.startswith(b"\xff\xd8\xff")

    refs = _reference_pages(pdf)
    assert len(refs) == 2
    assert all(img.startswith(b"\xff\xd8\xff") for img in refs)

    content_jpg = _layout_content(refs)
    jpg_urls = [item["image_url"]["url"] for item in content_jpg if item["type"] == "image_url"]
    assert len(jpg_urls) == 2
    assert all(url.startswith("data:image/jpeg;base64,") for url in jpg_urls)

    # 兼容直接传入 PNG 字节的旧调用/测试。
    content_png = _layout_content([png_page])
    png_urls = [item["image_url"]["url"] for item in content_png if item["type"] == "image_url"]
    assert png_urls[0].startswith("data:image/png;base64,")


def test_reprocess_plan_relocate_only_allowed_for_mineru_region():
    plan = reprocess_plan({"pipeline_version": PIPELINE_MINERU_REGION}, None, "relocate", source_provider="local_upload")
    assert plan == {"pipeline_version": PIPELINE_MINERU_REGION}

    with pytest.raises(BusinessError):
        reprocess_plan({"pipeline_version": PIPELINE_LEGACY}, None, "relocate", source_provider="local_upload")

    with pytest.raises(BusinessError):
        reprocess_plan(
            {"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "annotated", "source_url": "https://zujuan.xkw.com/123.html"},
            None,
            "relocate",
            source_provider="zjw",
        )


@pytest.mark.asyncio
async def test_relocate_reuses_verified_mineru_artifacts_and_skips_to_locating(
    clean_business_tables, db_session, monkeypatch
):
    admin = Identity(user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"), role=UserRole.admin)
    mineru_cfg = mineru_config_snapshot()
    pdf_sha = hashlib.sha256(b"fake-standard-pdf").hexdigest()
    fp = mineru_fingerprint(pdf_sha, mineru_cfg)

    batch = ImportBatch(created_by=admin.user_id, source="local_upload", input_payload={})
    paper = Paper(paper_title="指数函数讲义", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()

    def make_file(name: str, payload: bytes, ftype: str) -> File:
        return File(
            storage_key=f"test/{uuid.uuid4()}-{name}",
            original_filename=name,
            mime_type="application/octet-stream",
            size_bytes=len(payload),
            sha256=hashlib.sha256(payload).hexdigest(),
            file_type=ftype,
        )

    f_pdf = make_file("std.pdf", b"fake-standard-pdf", "standard_pdf")
    f_md = make_file("full.md", b"# math", "mineru_markdown")
    f_cl = make_file("content_list.json", b"[]", "mineru_content_list")
    f_layout = make_file("layout.json", b'{"pdf_info":[]}', "mineru_raw_json")
    f_img = make_file("fig1.jpg", b"\xff\xd8\xff\xd9", "mineru_image")
    db_session.add_all([f_pdf, f_md, f_cl, f_layout, f_img])
    await db_session.flush()

    parent = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.locating_questions,
        stage_inputs={
            "pipeline_version": PIPELINE_MINERU_REGION,
            "mineru_config": mineru_cfg,
        },
        stage_states={},
        stage_outputs={},
    )
    db_session.add(parent)
    await db_session.flush()

    art_pdf = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_pdf.id, stage="preparing_pdf",
        artifact_type="standard_pdf", artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
        checksum=f_pdf.sha256, artifact_metadata={"size_bytes": f_pdf.size_bytes},
    )
    art_md = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_md.id, stage="mineru",
        artifact_type="mineru_markdown", artifact_version=MINERU_ARTIFACT_VERSION,
        checksum=f_md.sha256, artifact_metadata={"mineru_fingerprint": fp},
    )
    art_cl = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_cl.id, stage="mineru",
        artifact_type="mineru_content_list", artifact_version=MINERU_ARTIFACT_VERSION,
        checksum=f_cl.sha256, artifact_metadata={"relative_path": "content_list.json"},
    )
    art_layout = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_layout.id, stage="mineru",
        artifact_type="mineru_raw_json", artifact_version=f"{MINERU_ARTIFACT_VERSION}:layout",
        checksum=f_layout.sha256, artifact_metadata={"relative_path": "layout.json"},
    )
    art_img = ProcessingArtifact(
        import_job_id=parent.id, file_id=f_img.id, stage="mineru",
        artifact_type="mineru_image", artifact_version=f"{MINERU_ARTIFACT_VERSION}:img1",
        checksum=f_img.sha256, artifact_metadata={"relative_path": "images/fig1.jpg"},
    )
    db_session.add_all([art_pdf, art_md, art_cl, art_layout, art_img])
    await db_session.flush()

    parent.stage_states = {
        "mineru": {
            "status": "succeeded",
            "progress": 1.0,
            "standard_pdf_checksum": f_pdf.sha256,
            "mineru_fingerprint": fp,
            "batch_id": "mineru-batch-1",
            "quality": {"contract": "mineru-layout-3.4.4-v1"},
            "artifact_ids": {
                "markdown": str(art_md.id),
                "content_list": str(art_cl.id),
                "raw_json": [str(art_layout.id)],
                "images": [str(art_img.id)],
            },
            "finished_at": datetime.now(timezone.utc).isoformat(),
        }
    }
    await db_session.commit()

    # 1. 指纹不匹配时必须 fail-closed 拒绝复用。
    mismatched_cfg = deepcopy(mineru_cfg)
    mismatched_cfg["request_parameters"]["model_version"] = "other"
    with pytest.raises(BusinessError):
        await _load_reusable_mineru_artifacts(
            db_session,
            artifact_job=parent,
            standard=art_pdf,
            selection={"mineru_config": mismatched_cfg},
        )

    # 2. 指纹匹配时通过 create_reprocess_job(mode="relocate") 直接跳过 mineru 进入 locating_questions。
    async def fake_inherit_config(db, inputs, target_pipeline, *, requested_pipeline=None, require_mineru_token=True):
        assert require_mineru_token is False
        return {
            "pipeline_version": PIPELINE_MINERU_REGION,
            "mineru_config": mineru_cfg,
            "configuration_mode": "inherit",
        }

    monkeypatch.setattr("app.services.imports.execution_config.inherit_config", fake_inherit_config)
    child = await create_reprocess_job(
        db_session,
        job_id=parent.id,
        mode="relocate",
        identity=admin,
        pipeline_version=PIPELINE_MINERU_REGION,
        configuration_mode="inherit",
    )
    child_id = child.id
    parent_id = str(parent.id)
    pdf_file_id = str(f_pdf.id)
    pdf_sha = f_pdf.sha256
    art_md_id = str(art_md.id)
    db_session.expire_all()
    persisted = await db_session.get(ImportJob, child_id)
    assert persisted is not None
    assert persisted.current_stage == ImportJobStage.locating_questions
    assert persisted.stage_states["preparing_pdf"]["status"] == "succeeded"
    assert persisted.stage_states["preparing_pdf"]["reused_from_job_id"] == parent_id
    assert persisted.stage_states["mineru"]["status"] == "succeeded"
    assert persisted.stage_states["mineru"]["reused_from_job_id"] == parent_id
    assert persisted.stage_states["mineru"]["mineru_fingerprint"] == fp
    assert persisted.stage_inputs["source_job_id"] == parent_id
    assert persisted.stage_inputs["standard_file_id"] == pdf_file_id
    assert persisted.stage_outputs["mineru"]["markdown"] != art_md_id
    assert len(persisted.stage_outputs["mineru"]["raw_json"]) == 1
    assert len(persisted.stage_outputs["mineru"]["images"]) == 1
    assert persisted.stage_outputs["preparing_pdf"]["checksum"] == pdf_sha
