"""导入任务 MinerU 阶段与质量门禁测试。"""

from __future__ import annotations

import json
from pathlib import Path
import hashlib
import uuid

import fitz
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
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
from app.pipeline.mineru_client import MinerUResult
from app.services.imports.mineru_quality import validate_mineru_result
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.prepare_pdf import ImportStageError
from tests.conftest import TEST_DB_SYNC_URL


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _result(tmp_path: Path, *, markdown: str = "# 试卷\n\n第 1 题：$x+1=2$\n") -> MinerUResult:
    root = tmp_path / "result"
    (root / "images").mkdir(parents=True)
    (root / "images" / "p1.png").write_bytes(b"png")
    markdown_path = root / "full.md"
    markdown_path.write_text(markdown, encoding="utf-8")
    content_path = root / "content_list.json"
    content_path.write_text(
        json.dumps(
            [
                {
                    "page_idx": 0,
                    "type": "text",
                    "text": "第 1 题：x+1=2",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return MinerUResult(
        batch_id="batch-1",
        request_id="request-1",
        markdown_path=markdown_path,
        content_list_path=content_path,
        asset_dir=root,
    )


def test_complete_mineru_output_passes_quality_gate(tmp_path):
    summary = validate_mineru_result(_result(tmp_path), pdf_page_count=1)

    assert summary["markdown_chars"] > 10
    assert summary["covered_pages"] == [1]
    assert summary["image_count"] == 0


@pytest.mark.parametrize(
    ("mutate", "code"),
    [
        (lambda result: result.markdown_path.unlink(), "MINERU_OUTPUT_INCOMPLETE"),
        (
            lambda result: result.content_list_path.write_text("not-json", encoding="utf-8"),
            "MINERU_OUTPUT_INCOMPLETE",
        ),
        (
            lambda result: result.content_list_path.write_text(
                '[{"page_idx": 2, "type": "text", "text": "x"}]', encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
        (
            lambda result: result.markdown_path.write_text(
                "# 试卷\n\n![](images/missing.png)\n", encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
        (
            lambda result: result.markdown_path.write_text(
                "# 试卷\n\n公式 $x+1=2\n", encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
        (
            lambda result: result.markdown_path.write_text(
                "# 试卷\n\n第 1 题：内容...", encoding="utf-8"
            ),
            "MINERU_QUALITY_FAILED",
        ),
    ],
)
def test_invalid_mineru_outputs_fail_quality_gate(tmp_path, mutate, code):
    result = _result(tmp_path)
    mutate(result)

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == code


class FakeClient:
    def __init__(self, result: MinerUResult, *, poll_error: Exception | None = None):
        self.result = result
        self.poll_error = poll_error
        self.submit_calls = 0
        self.poll_calls = 0

    async def submit_file(self, file_path, *, cancel_requested=None):
        self.submit_calls += 1
        assert file_path.read_bytes().startswith(b"%PDF")
        assert cancel_requested is None or not cancel_requested()
        return self.result.batch_id

    async def poll_result(self, batch_id, output_dir, *, cancel_requested=None):
        self.poll_calls += 1
        assert batch_id == self.result.batch_id
        if self.poll_error:
            raise self.poll_error
        return self.result


def test_run_mineru_persists_complete_result_and_is_idempotent(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)
    client = FakeClient(result)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        artifact = run_mineru(session, job_id, client=client)
        repeated = run_mineru(session, job_id, client=client)

        assert artifact.id == repeated.id
        assert client.submit_calls == 1
        assert client.poll_calls == 1
        artifacts = session.scalars(
            select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id)
        ).all()
        assert {item.artifact_type for item in artifacts} == {
            "standard_pdf",
            "mineru_markdown",
            "mineru_content_list",
            "mineru_image",
        }
        job = session.get(ImportJob, job_id)
        assert job.current_stage == ImportJobStage.splitting
        assert job.status == ImportJobStatus.running
        assert job.stage_states["mineru"]["quality"]["covered_pages"] == [1]


def test_submit_success_then_poll_failure_keeps_external_call_marker(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)
    client = FakeClient(result, poll_error=RuntimeError("token=/secret absolute=/tmp/private"))
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)

        assert raised.value.code == "MINERU_FAILED"
        job = session.get(ImportJob, job_id)
        assert job.stage_states["mineru"]["external_call_started"] is True
        assert job.stage_states["mineru"]["batch_id"] == "batch-1"
        assert "/tmp/private" not in str(job.error_detail)
        assert "secret" not in str(job.error_detail)


def _create_ready_job(session, storage_root: Path) -> uuid.UUID:
    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), "paper")
    content = document.tobytes()
    document.close()
    file_id = uuid.uuid4()
    storage_key = f"uploads/{file_id}.pdf"
    path = storage_root / storage_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    file_rec = File(
        id=file_id,
        storage_key=storage_key,
        original_filename="paper.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        file_type="standard_pdf",
    )
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="测试试卷", source_provider="local_upload", standard_file_id=file_id)
    session.add_all([file_rec, batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.mineru,
        stage_states={"preparing_pdf": {"status": "succeeded"}},
        stage_inputs={},
        stage_outputs={},
    )
    session.add(job)
    session.flush()
    paper.created_by_job_id = job.id
    session.add(
        ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_id,
            stage=ImportJobStage.preparing_pdf,
            artifact_type="standard_pdf",
            artifact_version="1",
            checksum=file_rec.sha256,
            artifact_metadata={"page_count": 1},
        )
    )
    session.commit()
    return job.id
