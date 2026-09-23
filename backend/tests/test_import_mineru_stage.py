"""导入任务 MinerU 阶段与质量门禁测试。"""

from __future__ import annotations

import json
from pathlib import Path
import hashlib
import uuid
from datetime import datetime, timedelta, timezone

import fitz
import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import (
    AuditEvent,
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
from app.services.imports.mineru_quality import _formula_delimiters_balanced
from app.services.imports.stages.mineru import (
    _lease_expired,
    _local_error,
    _localize_error,
    run_mineru,
)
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
    model_path = root / "model.json"
    model_path.write_text('[{"layout": "question"}]', encoding="utf-8")
    return MinerUResult(
        batch_id="batch-1",
        request_id="request-1",
        markdown_path=markdown_path,
        content_list_path=content_path,
        asset_dir=root,
        raw_json_paths=(model_path,),
    )


def test_complete_mineru_output_passes_quality_gate(tmp_path):
    summary = validate_mineru_result(_result(tmp_path), pdf_page_count=1)

    assert summary["markdown_chars"] > 10
    assert summary["covered_pages"] == [1]
    assert summary["image_count"] == 0


def test_rich_content_list_v2_passes_quality_gate(tmp_path):
    result = _result(
        tmp_path,
        markdown="# 试卷\n\n第 1 页完整内容。\n\n第 2 页最后一道题完整结束。\n",
    )
    result.content_list_path.write_text(
        json.dumps(
            [
                [
                    {
                        "type": "title",
                        "content": {
                            "level": 1,
                            "title_content": [
                                {"type": "text", "content": "第 1 页标题"}
                            ],
                        },
                    },
                    {
                        "type": "paragraph",
                        "content": {
                            "paragraph_content": [
                                {"type": "text", "content": "第 1 页完整内容。"}
                            ]
                        },
                    },
                ],
                [
                    {
                        "type": "paragraph",
                        "content": {
                            "paragraph_content": [
                                {
                                    "type": "text",
                                    "content": "第 2 页最后一道题完整结束。",
                                }
                            ]
                        },
                    }
                ],
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    summary = validate_mineru_result(result, pdf_page_count=2)

    assert summary["covered_pages"] == [1, 2]
    assert summary["content_blocks"] == 3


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
    assert raised.value.retryable is False


def test_content_list_with_only_page_metadata_fails(tmp_path):
    result = _result(tmp_path)
    result.content_list_path.write_text(
        json.dumps(
            [
                {
                    "page_idx": 0,
                    "type": "page_info",
                    "page_size": [1000, 1400],
                    "page_no": 1,
                }
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


def test_last_page_text_missing_from_markdown_is_silent_truncation(tmp_path):
    result = _result(tmp_path, markdown="# 试卷\n\n第 1 页完整内容。\n")
    result.content_list_path.write_text(
        json.dumps(
            [
                {"page_idx": 0, "type": "text", "text": "第 1 页完整内容。"},
                {
                    "page_idx": 1,
                    "type": "text",
                    "text": "第 2 页最后一道题完整结束。",
                    "bbox": [20, 100, 900, 500],
                    "page_size": [1000, 1400],
                },
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=2)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


def test_middle_page_metadata_only_does_not_count_as_page_coverage(tmp_path):
    result = _result(
        tmp_path,
        markdown="# 试卷\n\n第 1 页完整内容。\n\n第 3 页完整内容。\n",
    )
    result.content_list_path.write_text(
        json.dumps(
            [
                {"page_idx": 0, "type": "text", "text": "第 1 页完整内容。"},
                {"page_idx": 1, "type": "page_info", "page_size": [1000, 1400]},
                {"page_idx": 2, "type": "text", "text": "第 3 页完整内容。"},
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=3)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


@pytest.mark.parametrize("reference", ["images/missing.png", "../outside.png"])
def test_content_list_image_reference_must_be_safe_existing_file(
    tmp_path, reference
):
    result = _result(tmp_path, markdown="# 试卷\n\n第 1 页图片题。\n")
    result.content_list_path.write_text(
        json.dumps(
            [{"page_idx": 0, "type": "image", "img_path": reference}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


@pytest.mark.parametrize("reference", ["images/missing.png", "../outside.png"])
def test_markdown_image_reference_must_be_safe_existing_file(tmp_path, reference):
    result = _result(
        tmp_path,
        markdown=f"# 试卷\n\n第 1 题：$x+1=2$\n\n![]({reference})\n",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


def test_markdown_image_symlink_outside_unpack_root_fails(tmp_path):
    result = _result(
        tmp_path,
        markdown="# 试卷\n\n第 1 题：$x+1=2$\n\n![](images/link.png)\n",
    )
    outside = tmp_path / "outside.png"
    outside.write_bytes(b"png")
    (result.asset_dir / "images" / "link.png").symlink_to(outside)

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


def test_image_block_caption_does_not_bypass_invalid_reference(tmp_path):
    result = _result(tmp_path, markdown="# 试卷\n\n第 1 页图片题说明。\n")
    result.content_list_path.write_text(
        json.dumps(
            [
                {
                    "page_idx": 0,
                    "type": "image",
                    "caption": "第 1 页图片题说明。",
                    "img_path": "images/missing.png",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"
    assert raised.value.retryable is False


@pytest.mark.parametrize("flag", ["is_truncated", "truncated"])
def test_content_list_explicit_truncation_marker_fails(tmp_path, flag):
    result = _result(tmp_path)
    result.content_list_path.write_text(
        json.dumps(
            [{"page_idx": 0, "type": "text", "text": "第 1 题完整内容", flag: True}],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


@pytest.mark.parametrize(
    "markdown",
    [
        "# 试卷\n\n公式 $x+1=2",
        "# 试卷\n\n公式 \\(x+1=2",
        "# 试卷\n\n公式 \\[x+1=2\\)",
        "# 试卷\n\n公式 \\)x+1=2\\(",
        "# 试卷\n\n公式 $x \\(y$ z\\)",
    ],
)
def test_all_markdown_formula_delimiters_must_be_balanced(tmp_path, markdown):
    result = _result(tmp_path, markdown=markdown)

    with pytest.raises(ImportStageError) as raised:
        validate_mineru_result(result, pdf_page_count=1)

    assert raised.value.code == "MINERU_QUALITY_FAILED"


def test_naive_lease_timestamp_is_recoverable():
    assert _lease_expired({"attempt_expires_at": "2026-01-01T00:00:00"}) is True


def test_crossed_formula_delimiters_are_rejected():
    assert _formula_delimiters_balanced("$x \\(y$ z\\)") is False


@pytest.mark.parametrize(
    "code",
    [
        "MINERU_FAILED",
        "MINERU_CANCELLED",
        "MINERU_COMMIT_FAILED",
        "MINERU_OUTPUT_INCOMPLETE",
        "MINERU_ATTEMPT_STALE",
    ],
)
def test_local_mineru_stage_errors_are_not_retryable(code):
    assert _local_error(code, "本地错误").retryable is False


@pytest.mark.parametrize(
    "code",
    ["INVALID_PDF", "INVALID_FILE_CHECKSUM", "FILE_NOT_READABLE"],
)
def test_local_file_validation_errors_are_not_retryable(code):
    source = ImportStageError(code, "本地文件校验失败", retryable=True)

    normalized = _localize_error(source)

    assert normalized.code == code
    assert normalized.safe_message == source.safe_message
    assert normalized.retryable is False


class FakeClient:
    def __init__(self, result: MinerUResult, *, poll_error: Exception | None = None):
        self.result = result
        self.poll_error = poll_error
        self.submit_calls = 0
        self.poll_calls = 0

    async def submit_file(
        self,
        file_path,
        *,
        content_factory=None,
        cancel_requested=None,
    ):
        self.submit_calls += 1
        if content_factory is None:
            content = file_path.read_bytes()
        else:
            content = b"".join([chunk async for chunk in content_factory()])
            replay = b"".join([chunk async for chunk in content_factory()])
            assert replay == content
        assert content.startswith(b"%PDF")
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
            "mineru_raw_json",
        }
        raw_artifacts = [
            item for item in artifacts if item.artifact_type == "mineru_raw_json"
        ]
        assert len(raw_artifacts) == 1
        assert raw_artifacts[0].artifact_metadata["relative_path"] == "model.json"
        job = session.get(ImportJob, job_id)
        assert job.current_stage == ImportJobStage.splitting
        assert job.status == ImportJobStatus.running
        assert job.stage_states["mineru"]["quality"]["covered_pages"] == [1]
        assert job.stage_outputs["mineru"]["raw_json"] == [
            str(raw_artifacts[0].id)
        ]


def test_mineru_commit_failure_cleans_raw_json_rows_and_files(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        baseline_files = session.scalar(select(func.count()).select_from(File))
        real_commit = session.commit
        commit_calls = 0

        def fail_publish_commit():
            nonlocal commit_calls
            commit_calls += 1
            if commit_calls == 4:
                raise RuntimeError("forced publish commit failure")
            return real_commit()

        monkeypatch.setattr(session, "commit", fail_publish_commit)

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=FakeClient(_result(tmp_path)))

        assert raised.value.code == "MINERU_COMMIT_FAILED"
        assert session.scalar(select(func.count()).select_from(File)) == baseline_files
        assert session.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type != "standard_pdf",
            )
        ).all() == []
        assert not list(settings.STORAGE_ROOT.rglob("*.json"))
        assert not list(settings.STORAGE_ROOT.rglob("*.md"))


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


def test_active_mineru_lease_cannot_be_reclaimed(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeClient(_result(tmp_path))
    token = str(uuid.uuid4())
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            **job.stage_states,
            "mineru": {
                "status": "running",
                "attempt_token": token,
                "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(),
            },
        }
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=client)

        assert raised.value.code == "MINERU_IN_PROGRESS"
        assert client.submit_calls == 0
        session.refresh(job)
        assert job.stage_states["mineru"]["attempt_token"] == token


def test_expired_mineru_lease_can_be_reclaimed(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    client = FakeClient(_result(tmp_path))
    old_token = str(uuid.uuid4())
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, job_id, with_for_update=True)
        job.stage_states = {
            **job.stage_states,
            "mineru": {
                "status": "running",
                "attempt_token": old_token,
                "attempt_expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            },
        }
        session.commit()

        run_mineru(session, job_id, client=client)

        session.refresh(job)
        assert job.stage_states["mineru"]["attempt_token"] != old_token
        assert job.stage_states["mineru"]["status"] == "succeeded"


def test_submit_then_cancel_still_persists_external_call_evidence(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    result = _result(tmp_path)
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)

        class CancellingAfterSubmit(FakeClient):
            async def submit_file(
                self,
                file_path,
                *,
                content_factory=None,
                cancel_requested=None,
            ):
                batch_id = await super().submit_file(
                    file_path,
                    content_factory=content_factory,
                    cancel_requested=cancel_requested,
                )
                with sync_session_factory() as other:
                    job = other.get(ImportJob, job_id, with_for_update=True)
                    job.cancel_requested = True
                    other.commit()
                return batch_id

        with pytest.raises(ImportStageError) as raised:
            run_mineru(session, job_id, client=CancellingAfterSubmit(result))

        assert raised.value.code == "MINERU_CANCELLED"
        job = session.get(ImportJob, job_id)
        assert job.stage_states["mineru"]["external_call_started"] is True
        assert job.stage_states["mineru"]["mineru_batch_id"] == "batch-1"


def test_pdf_validation_failure_marks_job_failed_and_audited(
    sync_session_factory, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        job_id = _create_ready_job(session, settings.STORAGE_ROOT)
        artifact = session.scalar(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == job_id,
                ProcessingArtifact.artifact_type == "standard_pdf",
            )
        )
        file_rec = session.get(File, artifact.file_id)
        (settings.STORAGE_ROOT / file_rec.storage_key).write_bytes(b"not a pdf")

        with pytest.raises(ImportStageError):
            run_mineru(session, job_id, client=FakeClient(_result(tmp_path)))

        job = session.get(ImportJob, job_id)
        assert job.status == ImportJobStatus.failed
        assert job.current_stage == ImportJobStage.mineru
        assert session.scalar(
            select(AuditEvent).where(
                AuditEvent.import_job_id == job_id,
                AuditEvent.action == "import.mineru_failed",
            )
        ) is not None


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
